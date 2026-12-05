# Deploying Rewind (Render)

Rewind deploys as **one web service**: a Docker image that builds the dashboard and serves it from FastAPI on the
same URL as the API. The repo includes `Dockerfile` and a Render Blueprint (`render.yaml`).

## 1. Let the host reach MongoDB Atlas

Free hosts don't have fixed IP addresses. In Atlas, go to **Security → Network Access → Add IP Address** and add
`0.0.0.0/0` ("allow access from anywhere"). Access is still protected by the database user and password in the
connection string.

## 2. Create the service

1. Sign in at https://render.com with GitHub and give Render access to this repository.
2. Click **New → Blueprint**, pick this repo and branch, and click **Apply**.
3. Render asks for the secret values marked `sync: false` in `render.yaml`. Paste each one from your local `.env`:
   - `MONGODB_URI`
   - `GEMINI_API_KEY`
   - `COGNEE_API_KEY`
   - `COGNEE_BASE_URL`
   - `ARCHIL_API_KEY`
   - `NIMBLE_API_KEY` (optional: Nimble falls back to its labelled keyless mode)

   `ADMIN_TOKEN` and `EVIDENCE_SIGNING_KEY` are generated randomly for each deploy.
4. The first build takes about 5–8 minutes. The app is then live at `https://rewind-<something>.onrender.com`.

Open the URL. The **Systems** control in the header should read **6 live**.

## Notes

- **Free plan cold starts:** the service sleeps after about 15 minutes without traffic. The first visit after that
  takes up to a minute to wake it.
- **Single instance:** keep it at one instance. The change-stream watcher and recoveries run in the web process.
- **Public demo:** anyone with the link can use the demo buttons, and every recovery spends Gemini quota and Archil
  sandbox time. Policy changes need the generated admin token. All data is synthetic, and no keys are sent to the
  browser.
- **Same database:** the hosted app and your laptop share the same Atlas database (`MONGODB_DATABASE=rewind`), so a
  Reset on one shows on the other. Set a different `MONGODB_DATABASE` on Render to keep them separate.

## Local equivalent

```bash
cd frontend && npx vite build && cd ..
scripts/run_backend.sh     # also serves frontend/dist at http://localhost:8000
```
