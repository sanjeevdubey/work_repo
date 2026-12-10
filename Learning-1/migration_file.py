"""Import CSV and Excel files into PostgreSQL tables named after their folders.
Rows matching all imported column values already in the table are skipped.
Install: pip install pandas psycopg2-binary openpyxl
Set PGHOST, PGPORT, PGDATABASE, PGUSER, and PGPASSWORD, then run:
	python migration_file.py /Work_Space/work_repo/Learning-1 --batch-size 5000
"""

import argparse
import os
import re
import shutil
from pathlib import Path
from dotenv import load_dotenv
import pandas as pd
import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values
#Define the supported file extensions for import
SUPPORTED_EXTENSIONS = {".csv", ".xlsx", ".xls", ".xlsm"}



#########Function code started from here#########
def identifier(value, fallback):
	name = re.sub(r"\W+", "_", str(value).strip().lower()).strip("_")
	if not name:
		name = fallback
	if name[0].isdigit():
		name = "_" + name
	return name[:63]


def clean_columns(columns):
	names = []
	used = set()
	for index, value in enumerate(columns, 1):
		name = identifier(value, f"column_{index}")
		base = name
		suffix = 2
		while name in used:
			name = f"{base[:58]}_{suffix}"
			suffix += 1
		used.add(name)
		names.append(name)
	return names


def ensure_table(cursor, table_name, columns):
	table = sql.Identifier(table_name)
	if not columns:
		return
	definitions = sql.SQL(", ").join(
		sql.SQL("{} TEXT").format(sql.Identifier(column)) for column in columns
	)
	cursor.execute(
		sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(table, definitions)
	)
	for column in columns:
		cursor.execute(
			sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS {} TEXT").format(
				table, sql.Identifier(column)
			)
		)


def insert_frame(cursor, table_name, frame, batch_size):
	columns = clean_columns(frame.columns)
	if not columns or frame.empty:
		return 0
	frame.columns = columns
	column_list = sql.SQL(", ").join(sql.Identifier(column) for column in columns)
	incoming_columns = sql.SQL(", ").join(
		sql.SQL("incoming.{}").format(sql.Identifier(column)) for column in columns
	)
	matching_columns = sql.SQL(" AND ").join(
		sql.SQL("existing.{} IS NOT DISTINCT FROM incoming.{}").format(
			sql.Identifier(column), sql.Identifier(column)
		)
		for column in columns
	)
	statement = sql.SQL(
		"INSERT INTO {} ({}) "
		"SELECT {} FROM (VALUES %s) AS incoming ({}) "
		"WHERE NOT EXISTS (SELECT 1 FROM {} AS existing WHERE {})"
	).format(
		sql.Identifier(table_name),
		column_list,
		incoming_columns,
		column_list,
		sql.Identifier(table_name),
		matching_columns,
	)
	inserted = 0
	skipped = 0
	for start in range(0, len(frame), batch_size):
		batch = frame.iloc[start : start + batch_size]
		rows = [
			tuple(None if pd.isna(value) else str(value) for value in row)
			for row in batch.itertuples(index=False, name=None)
		]
		unique_rows = list(dict.fromkeys(rows))
		skipped += len(rows) - len(unique_rows)
		if unique_rows:
			execute_values(
				cursor,
				statement.as_string(cursor),
				unique_rows,
				page_size=batch_size,
			)
			inserted += cursor.rowcount
			skipped += len(unique_rows) - cursor.rowcount
		print(
			f"      Inserted {inserted:,} rows; skipped {skipped:,} duplicates",
			flush=True,
		)
	return inserted


def process_file(connection, path, table_name, batch_size):
	count = 0
	with connection:
		with connection.cursor() as cursor:
			if path.suffix.lower() == ".csv":
				header = pd.read_csv(path, nrows=0, encoding="utf-8-sig")
				ensure_table(cursor, table_name, clean_columns(header.columns))
				for frame in pd.read_csv(
					path, chunksize=batch_size, encoding="utf-8-sig"
				):
					columns = clean_columns(frame.columns)
					ensure_table(cursor, table_name, columns)
					count += insert_frame(cursor, table_name, frame, batch_size)
			else:
				with pd.ExcelFile(path) as workbook:
					for sheet in workbook.sheet_names:
						frame = pd.read_excel(workbook, sheet_name=sheet)
						columns = clean_columns(frame.columns)
						ensure_table(cursor, table_name, columns)
						count += insert_frame(cursor, table_name, frame, batch_size)
	return count


def main():
	load_dotenv()
	#root = Path(os.getenv("ROOT_PATH", "/Work_Space/Learning-1/"))
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("root", type=Path, help="Root containing table folders")
	parser.add_argument("--batch-size", type=int, default=5000)
	parser.add_argument("--archive-name", default="archive")
	args = parser.parse_args()
	root = args.root.expanduser().resolve()
	if not root.is_dir():
		parser.error(f"Input directory does not exist: {root}")
	if args.batch_size < 1:
		parser.error("--batch-size must be greater than zero")
	print("Batch size:", parser.parse_args().batch_size)

	archive = root / args.archive_name
	archive.mkdir(parents=True, exist_ok=True)
	#print(os.getenv("DB_HOST"))
	connection = psycopg2.connect(
		host=os.getenv("DB_HOST"),
		port=os.getenv("DB_PORT"),
		dbname=os.getenv("DB_NAME"),
		user=os.getenv("DB_USER"),
		password=os.getenv("DB_PASSWORD"),
	)
	with connection.cursor() as cursor:
		cursor.execute(
			sql.SQL("SET search_path TO {}").format(
				sql.Identifier(os.getenv("DB_SCHEMA", "public"))
			)
		)
	try:
		folders = [
			folder for folder in root.iterdir()
			if folder.is_dir() and folder.resolve() != archive.resolve()
		]
		files = []
		for folder in folders:
			table_name = identifier(folder.name, "data")
			files.extend(
				(path, folder, table_name)
				for path in folder.rglob("*")
				if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
			)

		for index, (path, folder, table_name) in enumerate(files, 1):
			print(f"[{index}/{len(files)}] {path} -> table {table_name}", flush=True)
			rows = process_file(connection, path, table_name, args.batch_size)
			destination = archive / folder.name / path.relative_to(folder)
			destination.parent.mkdir(parents=True, exist_ok=True)
			if destination.exists():
				destination = destination.with_name(
					f"{destination.stem}_{pd.Timestamp.now():%Y%m%d%H%M%S%f}{destination.suffix}"
				)
			shutil.move(str(path), str(destination))
			print(f"    Done: {rows:,} rows; archived {destination}", flush=True)
	finally:
		connection.close()


if __name__ == "__main__":
	main()
