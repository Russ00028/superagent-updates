# Deploy Master Dashboard - Interactive Instructions

I've prepared everything for deployment! Here's what to do:

---

## ✅ Files Ready

All files are created and ready in your `Superagentv3` folder:
- ✅ `github_storage.py`
- ✅ `config.py`
- ✅ `requirements.txt`
- ✅ `Procfile`
- ✅ `runtime.txt`
- ✅ `render.yaml`
- ✅ `.env.example`
- ✅ `DEPLOYMENT_GUIDE.md`
- ✅ Modified `auth.py`

---

## 📋 Deployment Checklist

### ☐ Part 1: GitHub Data Repository (5 minutes)

**You need to do this manually (requires your GitHub account):**

1. **Go to:** https://github.com/new

2. **Create repository:**
   - Name: `superagent-master-data`
   - Visibility: **Private** ⚠️ IMPORTANT!
   - Check: "Add a README file"
   - Click "Create repository"

3. **Upload your users.json:**
   - In new repo, click "Add file" → "Upload files"
   - Drag `g:\allbotdesktop\Superagentv3\data\master_data\users.json`
   - Commit: "Initial users"

4. **Create nodes.json:**
   - Click "Add file" → "Create new file"
   - Filename: `nodes.json`
   - Content:
   ```json
   {
     "nodes": []
   }
   ```
   - Commit: "Initial nodes"

5. **Create audit.log:**
   - Click "Add file" → "Create new file"
   - Filename: `audit.log`
   - Content:
   ```
   {"time":"2026-11-22 12:00:00","user":"system","role":"","node_id":"","ip":"","summary":"Master Dashboard initialized","ok":true}
   ```
   - Commit: "Initial audit log"

6. **Generate Personal Access Token:**
   - Go to: https://github.com/settings/tokens
   - Click "Generate new token (classic)"
   - Name: `SuperAgent Master`
   - Expiration: No expiration
   - Scope: Check ONLY `repo` ✅
   - Click "Generate token"
   - **COPY THE TOKEN!** (starts with `ghp_`)
   - Save it somewhere safe (Notepad)

✅ **GitHub repo ready!**

---

### ☐ Part 2: Push Code to GitHub (1 minute)

**Option A: Using Git Bash or Command Prompt:**

1. Open Git Bash or Command Prompt
2. Navigate to project:
   ```bash
   cd g:\allbotdesktop\Superagentv3
   ```

3. Add and commit files:
   ```bash
   git add github_storage.py config.py requirements.txt Procfile runtime.txt render.yaml .env.example DEPLOYMENT_GUIDE.md auth.py
   
   git commit -m "Add Master Dashboard cloud deployment support"
   
   git push
   ```

**Option B: Using GitHub Desktop:**

1. Open GitHub Desktop
2. Select `Superagentv3` repository
3. You'll see all new files in left panel
4. Add commit message: "Add Master Dashboard cloud deployment support"
5. Click "Commit to main"
6. Click "Push origin"

**Option C: Using VS Code:**

1. Open VS Code in your project folder
2. Click Source Control icon (left sidebar)
3. You'll see all changed files
4. Click "+" next to each new file to stage
5. Type commit message: "Add Master Dashboard cloud deployment support"
6. Click ✓ checkmark to commit
7. Click "Sync Changes" to push

✅ **Code pushed to GitHub!**

---

### ☐ Part 3: Deploy to Render.com (10 minutes)

**You need to do this manually (requires Render account):**

1. **Sign up for Render:**
   - Go to: https://render.com
   - Click "Get Started"
   - Choose "Sign in with GitHub" (easiest!)
   - Authorize Render to access your GitHub

2. **Create Web Service:**
   - Click "New +" → "Web Service"
   - Find `Superagentv3` repository
   - Click "Connect"

3. **Configure service:**
   
   **Basic Settings:**
   - Name: `superagent-master`
   - Region: `Singapore`
   - Branch: `main`
   - Root Directory: (leave blank)
   - Runtime: `Python 3`
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120 MasterDashboard:app`
   
   **Instance Type:**
   - Select: `Free`

4. **Add Environment Variables:**
   
   Click "Advanced" → "Add Environment Variable"
   
   Add these one by one:
   
   | Key | Value | Mark as Secret? |
   |-----|-------|----------------|
   | `ENVIRONMENT` | `production` | No |
   | `GITHUB_TOKEN` | Paste your `ghp_xxx...` token | ✅ Yes |
   | `GITHUB_REPO` | `YOUR_GITHUB_USERNAME/superagent-master-data` | No |
   | `GITHUB_BRANCH` | `main` | No |
   | `MASTER_SYNC_TOKEN` | Generate 32 random chars * | ✅ Yes |
   | `SECRET_KEY` | Generate 32 random chars * | ✅ Yes |
   | `MASTER_NAME` | `MPOPLAY MASTER` | No |

   **To generate random 32-char strings (PowerShell):**
   ```powershell
   -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})
   ```
   Run this twice (once for MASTER_SYNC_TOKEN, once for SECRET_KEY)

   **IMPORTANT:** Replace `YOUR_GITHUB_USERNAME` with your actual GitHub username!

5. **Deploy:**
   - Click "Create Web Service"
   - Wait 3-5 minutes
   - Watch the logs

6. **Get your URL:**
   - After deployment, Render shows your URL:
   - `https://superagent-master.onrender.com`
   - **SAVE THIS URL!**

✅ **Master deployed to cloud!**

---

### ☐ Part 4: Setup Keep-Alive (5 minutes)

**Keep Master awake 24/7:**

1. **Sign up for UptimeRobot:**
   - Go to: https://uptimerobot.com
   - Sign up (free)

2. **Add Monitor:**
   - Click "Add New Monitor"
   - Monitor Type: `HTTP(s)`
   - Friendly Name: `SuperAgent Master`
   - URL: `https://superagent-master.onrender.com/api/master/health`
   - Monitoring Interval: `5 minutes`
   - Click "Create Monitor"

✅ **Master will stay awake!**

---

### ☐ Part 5: Test Deployment (5 minutes)

1. **Visit Master Dashboard:**
   - Open: `https://superagent-master.onrender.com`
   - Should see login page

2. **Login:**
   - Username: `admin` or `russel` or `jron`
   - Password: (your existing password)

3. **Test GitHub integration:**
   - Create a test user
   - Go to your GitHub repo: `https://github.com/YOUR_USERNAME/superagent-master-data`
   - Check "Commits" - should see new commit!
   - Click `users.json` - new user should be there!

✅ **Deployment working!**

---

### ☐ Part 6: Update Nodes (2 min per node)

**On each Node PC:**

1. **Edit file:** `g:\allbotdesktop\Superagentv3\node_config.json`

2. **Change to:**
   ```json
   {
     "master_url": "https://superagent-master.onrender.com",
     "sync_token": "YOUR_MASTER_SYNC_TOKEN_FROM_RENDER"
   }
   ```
   (Use the MASTER_SYNC_TOKEN you generated for Render)

3. **Restart SuperAgent**

4. **Check logs:**
   Should see: `✅ Synced XX users from Master`

✅ **Nodes connected to cloud!**

---

## 🎉 You're Done!

Your Master Dashboard is now live at:
```
https://superagent-master.onrender.com
```

**Access from anywhere!**

---

## 📝 Summary

**What you created:**
- Private GitHub repo for data storage
- GitHub Personal Access Token
- Render.com web service (free)
- UptimeRobot monitor (free)

**Cost:** $0/month (100% free!)

---

## 🆘 Need Help?

1. Check Render logs for errors
2. Test health endpoint: `https://your-url.onrender.com/api/master/health`
3. See `DEPLOYMENT_GUIDE.md` for detailed troubleshooting

---

## 📞 Questions?

If you get stuck on any step, let me know which part and I'll help you through it!
