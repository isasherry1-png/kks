# Deploying KKS Technologies Attandance Calulator (24/7 Cloud URL)

Your application is ready for 24/7 cloud hosting with **Admin Password protection** and **persistent SQLite storage**.

---

## Option A: Deploy on Render (Recommended — Includes `render.yaml` Blueprint)

1. Push this project folder to a **private GitHub repository**.
2. Sign in to [Render](https://render.com) → click **New +** → **Blueprint**.
3. Connect your GitHub repository. Render automatically detects `render.yaml`.
4. When prompted, enter your chosen **`ADMIN_PASSWORD`** (the username defaults to `admin`).
5. Click **Apply**. Render builds the Docker container, attaches a 1 GB persistent disk at `/data`, and gives you a permanent HTTPS URL such as:
   `https://kks-attendance-calculator.onrender.com`
6. *(Optional)* In Render → **Settings → Custom Domains**, link your own domain (e.g., `attendance.kkstechnologies.com`).

> **Note:** On Render, a Persistent Disk (`/data`) requires the Starter plan or higher so your uploaded ZKTime files and manual corrections survive restarts.

---

## Option B: Deploy on Railway

1. Push this project folder to a **private GitHub repository**.
2. Sign in to [Railway](https://railway.app) → **New Project** → **Deploy from GitHub repo**.
3. Railway automatically uses `Dockerfile` and `railway.toml`.
4. Open your service → **Volumes** → **Add Volume** mounted at `/data`.
5. Open **Variables** and add:
   - `ATTENDANCE_DB_PATH` = `/data/attendance.db`
   - `ADMIN_USERNAME` = `admin`
   - `ADMIN_PASSWORD` = *(your strong password)*
   - `SESSION_SECRET` = *(any long random string)*
6. Open **Settings → Networking → Generate Domain** to get your permanent `https://...up.railway.app` URL.

---

## Option C: Run Locally or on Office Wi-Fi

- **On this PC only:** Double-click `start.bat` → opens `http://127.0.0.1:8000`
- **On Office Wi-Fi / LAN:** Run:
  ```powershell
  $env:HOST="0.0.0.0"
  .\.venv\Scripts\python.exe run.py
  ```
  Then open `http://<YOUR-PC-IP>:8000` from any phone or computer on the same office Wi-Fi.
  On first visit without `ADMIN_PASSWORD` set, the app prompts you to create an Admin Password in the browser.
