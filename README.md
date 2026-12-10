Working....



To merge changes into your main branch, switch to main and run git merge <branch-:

bash
# 1. Switch to the main branch
git switch main

# 2. Update main with the latest remote changes
git pull origin main

# 3. Merge your branch into main
git merge <branch-name>

# 4. Push the updated main branch to your remote repository
git push origin main