# Master Dashboard Cloud Deployment Guide

This guide walks you through deploying the Master Dashboard to Render.com as a free, always-on web application.

## Prerequisites

- ✅ GitHub account
- ✅ Render.com account (free - sign up with GitHub)
- ✅ Your existing users.json file (we'll use it)

---

## Part 1: Create GitHub Data Repository

This private repository will store all Master data (users, nodes, audit logs).

### Step 1: Create Repository

1. Go to https://github.com/new
2. **Repository name:** `superagent-master-data`
3. **Description:** "Data storage for SuperAgent Master Dashboard"
4. **Visibility:** ⚠️ **Private** (important!)
5. **Initialize:** ✅ Check "Add a README file"
6. Click "Create repository"

### Step 2: Upload Initial Data Files

1. In your new repo, click "Add file" → "Create new file"

2. **Create `users.json`:**
   - Filename: `users.json`
   - Content: Copy from `g:\allbotdesktop\Superagentv3\data\master_data\users.json`
   - (Your existing users.json with 65 users)
   - Commit: "Initial users"

3. **Create `nodes.json`:**
   - Filename: `nodes.json`
   - Content:
   ```json
   {
     "nodes": []
   }
   ```
   - Commit: "Initial nodes"

4. **Create `audit.log`:**
   - Filename: `audit.log`
   - Content:
   ```
   {"time":"2026-11-22 00:00:00","user":"system","role":"","node_id":"","ip":"","summary":"Master Dashboard initialized","ok":true}
   ```
   - Commit: "Initial audit log"

5. **Create `master_config.json`:**
   - Filename: `master_config.json`
   - Content:
   ```json
   {
     "master_name": "MPOPLAY MASTER",
     "port": 9091,
     "sync_token": "",
     "poll_interval_sec": 5,
     "request_timeout_sec": 4,
     "auto_register": true,
     "auto_discover": true,
     "discover_interval_sec": 120,
     "nodes": []
   }
   ```
   - Commit: "Initial config"

### Step 3: Generate Personal Access Token

1. Go to GitHub Settings → Developer settings → Personal access tokens → Tokens (classic)
2. Click "Generate new token (classic)"
3. **Note:** `SuperAgent Master Dashboard`
4. **Expiration:** No expiration (or 1 year)
5. **Scopes:** Select **ONLY**:
   - ✅ `repo` (Full control of private repositories)
6. Click "Generate token"
7. ⚠️ **COPY THE TOKEN** - You can't see it again!
   - Format: `ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
8. Save it securely (you'll need it for Render)

---

## Part 2: Deploy to Render.com

### Step 1: Sign Up for Render

1. Go to https://render.com
2. Click "Get Started"
3. Sign up with GitHub (easiest - auto-connects your repos)

### Step 2: Create Web Service

1. In Render dashboard, click "New +" → "Web Service"
2. Click "Connect" next to your GitHub account
3. Find and select: `Superagentv3` repository
4. Click "Connect"

### Step 3: Configure Service

**Basic Settings:**
- **Name:** `superagent-master` (or your choice)
- **Region:** Singapore (closest to you)
- **Branch:** `main`
- **Root Directory:** Leave blank
- **Runtime:** Python 3
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `gunicorn --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120 MasterDashboard:app`

**Instance Type:**
- Select: **Free**

### Step 4: Set Environment Variables

Click "Environment" tab, then "Add Environment Variable" for each:

| Key | Value | Secret? |
|-----|-------|---------|
| `ENVIRONMENT` | `production` | No |
| `GITHUB_TOKEN` | `ghp_xxx...` (your token from Part 1) | ✅ Yes |
| `GITHUB_REPO` | `yourusername/superagent-master-data` | No |
| `GITHUB_BRANCH` | `main` | No |
| `MASTER_SYNC_TOKEN` | Generate 32-char random | ✅ Yes |
| `SECRET_KEY` | Generate 32-char random | ✅ Yes |
| `MASTER_NAME` | `MPOPLAY MASTER` | No |

**To generate random tokens (PowerShell):**
```powershell
-join ((48..57) + (65..90) + (97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})
```

**Example:**
- `MASTER_SYNC_TOKEN`: `Kq7mP2xN9vL4jR8sW3bF6gH1cT5yU0zA`
- `SECRET_KEY`: `Xw9pQ4rM7tK2nV6cB3hL8jF5gY1sD0eA`

**Replace `yourusername` with your actual GitHub username!**

### Step 5: Deploy

1. Scroll down and click "Create Web Service"
2. Render will now:
   - Clone your repository
   - Install Python dependencies
   - Start the application
3. Wait 2-5 minutes for first deployment
4. Watch the logs for any errors

### Step 6: Get Your Master URL

Once deployed, Render will assign you a URL:
```
https://superagent-master.onrender.com
```

(Replace `superagent-master` with whatever name you chose)

---

## Part 3: Setup Keep-Alive (Prevent Sleep)

Render free tier sleeps after 15 minutes of inactivity. Let's keep it awake!

### Option A: UptimeRobot (Recommended - 100% Free)

1. Go to https://uptimerobot.com
2. Sign up (free account)
3. Click "Add New Monitor"
4. Configure:
   - **Monitor Type:** HTTP(s)
   - **Friendly Name:** SuperAgent Master
   - **URL:** `https://superagent-master.onrender.com/api/master/health`
   - **Monitoring Interval:** 5 minutes
   - **Monitor Timeout:** 30 seconds
5. Click "Create Monitor"

✅ Done! Your Master will now stay awake 24/7.

### Option B: Cron-job.org (Alternative)

1. Go to https://cron-job.org
2. Sign up (free)
3. Create job:
   - **Title:** SuperAgent Master Keep-Alive
   - **URL:** `https://superagent-master.onrender.com/api/master/health`
   - **Schedule:** Every 5 minutes
4. Save

---

## Part 4: Test Deployment

### Test 1: Access Master Dashboard

1. Visit: `https://superagent-master.onrender.com`
2. You should see the login page
3. Login with existing admin credentials:
   - Username: `admin` or `russel` or `jron` etc.
   - Password: (your existing password)

### Test 2: Verify GitHub Integration

1. After logging in, create a test user
2. Go to your GitHub data repo: `https://github.com/yourusername/superagent-master-data`
3. Check commits - you should see a new commit: "username updated users database"
4. Click on `users.json` - your new user should be there!

### Test 3: Check Logs

1. In Render dashboard, go to your service
2. Click "Logs" tab
3. Look for:
   ```
   ✅ GitHub storage initialized: yourusername/superagent-master-data
   ✅ GitHub storage enabled for Master
   ```

---

## Part 5: Update Node PCs

Now that Master is in the cloud, update each Node PC to connect to it.

### On Each Node PC:

1. Open: `g:\allbotdesktop\Superagentv3\node_config.json`

2. **Before:**
   ```json
   {
     "master_url": "http://192.168.1.10:9091",
     "sync_token": "old-local-token"
   }
   ```

3. **After:**
   ```json
   {
     "master_url": "https://superagent-master.onrender.com",
     "sync_token": "Kq7mP2xN9vL4jR8sW3bF6gH1cT5yU0zA"
   }
   ```
   (Use the MASTER_SYNC_TOKEN you set in Render)

4. Save file

5. Restart SuperAgent (Mpobot.exe)

6. Check Node logs:
   ```
   ✅ Synced XX users from Master (https://superagent-master.onrender.com)
   ✅ Connected to Master: MPOPLAY MASTER
   ```

### Test Node Connection:

1. In Master Dashboard (web), go to Nodes page
2. Your Node should appear in the list
3. Status should be "Online" (green)

---

## Part 6: Turn Off Local Master

Once all Nodes are connected to the cloud Master:

1. Close local `Master.exe` on your office PC
2. Nodes will continue working (they're now connected to cloud)
3. You can now access Master from anywhere: `https://superagent-master.onrender.com`

---

## Troubleshooting

### Problem: "GitHub storage initialization failed"

**Check:**
- Is `GITHUB_TOKEN` set correctly in Render?
- Is `GITHUB_REPO` correct? (format: `username/repo-name`)
- Did you give the token `repo` scope?

**Fix:**
1. Go to Render → Your service → Environment
2. Verify token is correct
3. Click "Manual Deploy" → "Deploy latest commit"

### Problem: "Authentication failed" to GitHub

**Fix:**
1. Go to GitHub → Settings → Developer settings → Tokens
2. Find your token, click on it
3. Check it has `repo` scope
4. If not, regenerate token with correct scope
5. Update in Render environment variables

### Problem: Nodes can't connect to Master

**Check:**
- Is `master_url` correct in `node_config.json`? (should be HTTPS)
- Is `sync_token` the same as `MASTER_SYNC_TOKEN` in Render?
- Can you access Master URL in browser?

**Fix:**
1. Test URL in browser: `https://superagent-master.onrender.com/api/master/health`
2. Should return: `{"success": true, ...}`
3. If not, check Render logs for errors

### Problem: Changes not persisting

**Check:**
- Look at Render logs: Are GitHub writes succeeding?
- Check GitHub repo: Are commits being created?

**Fix:**
1. Check Render logs for GitHub errors
2. Verify token hasn't expired
3. Check repo still exists and is accessible

---

## Success Checklist

- ✅ GitHub data repo created (private)
- ✅ GitHub Personal Access Token generated
- ✅ Master deployed to Render.com
- ✅ Environment variables set
- ✅ UptimeRobot monitoring active
- ✅ Master accessible via web URL
- ✅ GitHub commits working (data persists)
- ✅ All Nodes updated with new master_url
- ✅ Nodes connecting to cloud Master
- ✅ Local Master.exe turned off

---

## Your Master Dashboard URL

After deployment, save this URL:

```
https://superagent-master.onrender.com
```

**Access it from:**
- ✅ Office PC
- ✅ Home laptop
- ✅ Mobile phone
- ✅ Anywhere with internet!

**Admin users who can login:**
- admin
- ghannizel
- johnlouie
- jron
- lramon
- russel
- verwin
- vreyna

---

## Next Steps

1. **Share the URL** with your team
2. **Bookmark it** for easy access
3. **Test all features** (create users, manage nodes, etc.)
4. **Monitor** Render logs for first few days
5. **Backup** GitHub repo weekly (it's already backed up by Git history!)

---

## Support

If you encounter issues:

1. **Check Render logs** first (most errors show here)
2. **Check GitHub repo** (are commits being created?)
3. **Test health endpoint:** `https://your-master.onrender.com/api/master/health`
4. **Review this guide** for missed steps

---

## Cost Summary

- ✅ Render.com Free Tier: **$0/month**
- ✅ UptimeRobot Free: **$0/month**
- ✅ GitHub Private Repo: **$0/month**

**Total: $0/month** 🎉

---

Congratulations! Your Master Dashboard is now live in the cloud! 🚀
