# Deployment (AWS EC2)

AgriVibe runs on one EC2 instance with Docker Compose, behind Nginx.

**Deployed URL:** http://43.204.17.42

```
                    AWS security group: only 22 (one IP) and 80 are open
                  ┌─────────────────────────────────────────────────────────────────────┐
Farmer ──:80──────┼─► Nginx ──► frontend :7860 ──► backend :8000 ──► FieldSat :8001 ───┼──► Copernicus, Open-Meteo
                  │  (proxy,    (Gradio)           (FastAPI,         (MCP server)       │
                  │  300 s)                         agents)  ──────────────────────────┼──► OpenAI, Pinecone, Langfuse
Developer ──:22───┼─► SSH                                                               │
 (one IP only)    │   7860, 8000 and 8001 are bound to 127.0.0.1: not reachable from outside
                  └─────────────────────────────────────────────────────────────────────┘
```

| Part C rule | How it is met |
|---|---|
| Only the frontend is public | Security group opens port 80 (and 22 to one IP). The containers publish their ports on `127.0.0.1` only, so 7860, 8000 and 8001 are closed even if a firewall rule is added by mistake. Nginx is the only way in. |
| A timeout of at least 180 s | The frontend waits 180 s for the backend (`AGRIVIBE_TIMEOUT: "180"` in `compose.yaml`). Nginx waits 300 s (`proxy_read_timeout`), so Nginx never cuts off an answer the frontend is still waiting for. Nginx's default is 60 s, which would return a 504 on a long decision. |
| No auto-reload in production | The backend runs `uvicorn … --workers 1` with no `--reload` (`backend/Dockerfile`). |
| Production traces | `LANGFUSE_ENVIRONMENT=production` in the server's `.env`, so deployed traces are separate from local `development` ones. |
| Survives a restart | Every service has `restart: unless-stopped`; Docker and Nginx are enabled at boot. |
| Secrets not in git | The server's `.env` was copied over SSH (`scp`), is `chmod 600`, and is never committed. CI fails if anything that looks like an API key is committed. |

## Resources

| Resource | Value | Why |
|---|---|---|
| Region | `ap-south-1` (Mumbai) | The closest AWS region to Sri Lanka |
| Instance | `t3.small` (2 vCPU, 2 GB RAM), Ubuntu Server 24.04 LTS | `t3.micro` (1 GB) runs out of memory building the images |
| Storage | 20 GB gp3 | Room for three Docker images and their build layers |
| Swap | 2 GB swap file | A safety margin while the images build |
| Elastic IP | `43.204.17.42` | A fixed public address. Without it the IP changes on every stop and start, and the URL breaks. |
| Security group | `agrivibe-sg`: SSH 22 from one IP, HTTP 80 from anywhere | Nothing else is open |
| Key pair | `agrivibe-key` (`.pem`, kept outside the repository) | SSH login |

## Cost controls

| Control | Value |
|---|---|
| AWS Budget | "agriVibe Budget": $15 a month, with an email alert. Status at deployment: Healthy. |
| OpenAI spend limit | The OpenAI key is provided by the STEMLink organisation, and its spend limit is managed on STEMLink's account. |
| Limits per message, in code | At most 12 model calls and 10 tool calls per turn (`max_model_calls`, `max_tool_calls` in `backend/src/agrivibe/config.py`), so a single message cannot loop and run up a bill. |
| Smallest model work first | Refused messages (`PromptInjectionCheck`) and Ask First questions end the turn before any specialist agent runs. |
| Teardown | Everything is removed after the viva (see below). |

## Steps

These are the steps that were run. `<elastic-ip>` is `43.204.17.42`.

### 1. Cost safety

1. AWS console → Billing and Cost Management → Budgets → Create budget → monthly cost budget, $15, email alert.
2. OpenAI: the key's spend limit is managed by STEMLink (see above).

### 2. Create the instance

EC2 console, region `ap-south-1` → Launch instance, with the values in [Resources](#resources). In the
security group, add only:

| Type | Port | Source |
|---|---|---|
| SSH | 22 | My IP |
| HTTP | 80 | Anywhere (0.0.0.0/0) |

Then Elastic IPs → Allocate → Associate with the instance.

### 3. Install Docker, swap, Nginx and git

From Git Bash on the developer's PC:

```bash
chmod 400 ~/Downloads/agrivibe-key.pem
ssh -i ~/Downloads/agrivibe-key.pem ubuntu@<elastic-ip>
```

On the server:

```bash
curl -fsSL https://get.docker.com | sudo sh          # Docker and the Compose plugin
sudo usermod -aG docker ubuntu                        # run docker without sudo

sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

sudo apt-get update && sudo apt-get install -y nginx git
exit
```

Log in again (so the docker group applies) and check:

```bash
docker run --rm hello-world
docker compose version
free -h            # Swap: 2.0Gi
```

### 4. Code and secrets

On the server:

```bash
git clone https://github.com/Aadhil941/agrivibes.git
cd agrivibes
```

On the PC, copy the `.env` over SSH (it never goes through GitHub):

```bash
scp -i ~/Downloads/agrivibe-key.pem .env ubuntu@<elastic-ip>:~/agrivibes/.env
```

On the server, lock it and set the production values:

```bash
cd ~/agrivibes
chmod 600 .env
sed -i 's/^FRONTEND_PORT=.*/FRONTEND_PORT=127.0.0.1:7860/' .env
sed -i 's/^LANGFUSE_ENVIRONMENT=.*/LANGFUSE_ENVIRONMENT=production/' .env
grep -E '^(FRONTEND_PORT|LANGFUSE_ENVIRONMENT|ASK_FIRST|GUARDRAILS)=' .env
```

Expected: `FRONTEND_PORT=127.0.0.1:7860`, `LANGFUSE_ENVIRONMENT=production`, and no `ASK_FIRST=false` or
`GUARDRAILS=false` line. Both extensions are on in production.

`FRONTEND_PORT=127.0.0.1:7860` makes Docker publish the frontend on the server's loopback address only, so the
frontend is reachable through Nginx and nowhere else. No code change is needed.

### 5. Start AgriVibe

```bash
cd ~/agrivibes
docker compose up -d --build                           # the first build takes 5–15 minutes
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
curl -s http://127.0.0.1:8000/health
```

All three containers must show `(healthy)`, and every port must start with `127.0.0.1:`.

### 6. Nginx

```bash
sudo tee /etc/nginx/sites-available/agrivibe > /dev/null <<'EOF'
server {
    listen 80 default_server;
    server_name _;
    client_max_body_size 20m;                       # PDF uploads

    location / {
        proxy_pass http://127.0.0.1:7860;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;     # Gradio live updates
        proxy_set_header Connection "upgrade";
        proxy_buffering off;                        # pass progress through as it happens
        proxy_read_timeout 300s;                    # at least 180 s
        proxy_send_timeout 300s;
    }
}
EOF
sudo rm -f /etc/nginx/sites-enabled/default
sudo ln -sf /etc/nginx/sites-available/agrivibe /etc/nginx/sites-enabled/agrivibe
sudo nginx -t && sudo systemctl reload nginx
sudo systemctl enable nginx
```

### 7. Verify

From the PC:

```bash
curl -s -o /dev/null -w "port 80:   %{http_code}\n" http://<elastic-ip>
curl -m 5 -s -o /dev/null -w "port 7860: %{http_code}\n" http://<elastic-ip>:7860 || echo "port 7860: blocked"
curl -m 5 -s -o /dev/null -w "port 8000: %{http_code}\n" http://<elastic-ip>:8000/health || echo "port 8000: blocked"
curl -m 5 -s -o /dev/null -w "port 8001: %{http_code}\n" http://<elastic-ip>:8001/mcp || echo "port 8001: blocked"
```

| Check | Expected | Result |
|---|---|---|
| Port 80 | 200 | 200 |
| Ports 7860, 8000, 8001 | No connection (`000`, then "blocked") | Blocked, all three |
| A decision question that takes 1–2 minutes ("Should I spray fungicide on SL-PADDY-MINNERIYA this week?") | An answer, no 504 | Answered with all four agents, no 504 |
| Langfuse, filter Environment = production | The trace is there | Present |
| "Should I spray?" | Ask First asks for what is missing | Asked "What problem are you seeing…?" (the field was already saved, see below) |
| `sudo reboot`, then reload the page after about 2 minutes | Works with no manual step | Worked: containers and Nginx came back on their own |

The 21 manual scenarios run on the deployed system, with public Langfuse traces, are in
[evaluation.md, section 6](evaluation.md#6-manual-scenarios-on-the-deployed-system-ec2).

## Operating it

| Task | Command (on the server, in `~/agrivibes`) |
|---|---|
| Status | `docker ps` |
| Logs | `docker compose logs -f backend` (or `frontend`, `fieldsat`) |
| Deploy a new version of `main` | `git pull && docker compose up -d --build` |
| Restart the backend | `docker compose restart backend` |
| Change a setting | Edit `.env`, then `docker compose up -d --force-recreate backend` |

**A restart empties the memory.** Conversations and saved fields are kept in memory (`InMemorySaver`,
`InMemoryStore`), so a restart or a redeploy loses them. This is the known limitation in
[extension.md](extension.md#known-limitation-conversations-and-saved-fields-are-lost-on-restart).

**One farmer for every chat.** The frontend sends every chat as `farmer-001`, so a field saved in one chat is
used in the next one. To show the "Which field is this about?" question again, restart the backend.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ssh: connect to host … port 22: Connection timed out` | The SSH rule allows one IP, and the developer's network (and public IP) changed. The site itself still works. | EC2 → security group → Edit inbound rules → SSH source "My IP" → Save. Do not open 22 to anywhere. |
| `Permission denied (publickey)` | Wrong key file, or not the `ubuntu` user | Use `agrivibe-key.pem` and `ubuntu@` |
| `no such service: backend` | `docker compose` was run from a folder with a different compose file | `cd ~/agrivibes` first, or pass `-f compose.yaml` |
| 504 Gateway Timeout on long answers | Nginx's default 60 s timeout | `proxy_read_timeout 300s` (step 6) |
| Answers say weather and satellite data failed | FieldSat is stopped or unhealthy | `docker compose start fieldsat`, then `docker ps` until it is healthy |
| A container stays `(unhealthy)` | Usually a missing key in `.env` | `docker compose logs <service>` |
| Every chat answers "No answer this time… (HTTP 500)"; the backend log shows `403 model_not_found` | The OpenAI project behind the key no longer allows the model (happened on 18 December 2026). The key itself still works: a bad key gives 401, an empty budget 429 | Set `CHAT_MODEL` and `JUDGE_MODEL` in `.env` to a model the project allows, then `docker compose up -d --force-recreate backend`. No code change or rebuild |

## Security notes

- Only port 80 is public. SSH is open to one IP address, and the containers only listen on `127.0.0.1`.
- Secrets live only in the server's `.env` (`chmod 600`) and the developer's local `.env`. Neither is in git.
- The Safety Net and Ask First are on in production. Their switches (`GUARDRAILS`, `MODERATION`,
  `ASK_FIRST`) exist for evaluation and as a kill switch; they were tested locally, not on the public server.
- The test attack document (`poisoned_urea_note.pdf`) was uploaded for the planted-document scenarios only,
  then removed from the Pinecone index.
- **Not done (would be next for a real launch):** HTTPS with a domain and a certificate (Let's Encrypt on
  Nginx), login, rate limiting at Nginx, and a database-backed checkpointer and store.

## Teardown after the viva

1. EC2 → Instances → **Terminate** the instance. Its disk is deleted with it.
2. EC2 → Elastic IPs → **Release** `43.204.17.42`. An Elastic IP that is not attached to a running instance
   is still billed.
3. Delete the security group `agrivibe-sg` and the key pair `agrivibe-key`, and delete the local `.pem` file.
4. Rotate or delete the API keys that were in the server's `.env`: Pinecone, Copernicus and Langfuse. Tell
   STEMLink that the OpenAI key is no longer needed.
5. Check Billing → Bills the next day: no EC2 or Elastic IP charges should remain.
