# Oracle Cloud Always Free (`24/7` Permanent Public URL)

Run the entire stack **24/7 with persistent SQLite** on an Oracle Cloud Infrastructure (OCI) Always Free ARM64 VM (`VM.Standard.A1.Flex`: up to `2 OCPUs`, `12 GB RAM`, `200 GB` total block storage) for `$0.00/month`.

---

## Step 1: Create the Always Free VM in Oracle Cloud

1. Sign in to [Oracle Cloud Console](https://cloud.oracle.com/) -> **Compute -> Instances -> Create Instance**.
2. Configure:
   - **Image:** Canonical Ubuntu `24.04` Minimal/Standard (`aarch64`).
   - **Shape:** Ampere `VM.Standard.A1.Flex` -> **`2` OCPUs, `12 GB` RAM** (stays inside Always Free limits).
   - **Boot Volume:** `50 GB`–`100 GB` (Always Free includes `200 GB` total across boot + block volumes).
   - **SSH Key:** Upload or download your SSH key pair.
3. Click **Create** and note the instance **Public IP**.

---

## Step 2: Open Ports `80` and `443` in OCI Virtual Cloud Network (VCN)

1. Open your instance -> click its **Subnet** -> click the **Security List** (`Default Security List-...`).
2. Add an **Ingress Rule**:
   - **Source CIDR:** `0.0.0.0/0`
   - **IP Protocol:** `TCP`
   - **Destination Port Range:** `80,443`
   - **Description:** `Allow HTTP/HTTPS for Caddy`

---

## Step 3: Get a Free Permanent HTTPS Domain (Recommended)

Caddy automatically provisions free Let's Encrypt TLS certificates when given a hostname:
- Claim a free subdomain on [DuckDNS](https://www.duckdns.org/) (e.g., `my-supply-chain.duckdns.org`) and point it at your OCI Public IP, **or**
- Leave `PUBLIC_DOMAIN` unset to access immediately over `http://<OCI_PUBLIC_IP>`.

---

## Step 4: Deploy via SSH from GitHub

SSH into your Ubuntu VM and run:

```bash
git clone https://github.com/iamwarriorofmyuniverse-coder/supply-chain-orchestrator.git
cd supply-chain-orchestrator

# Option A: HTTPS with DuckDNS / custom domain + built-in deterministic guardrail ($0.00 LLM):
PUBLIC_DOMAIN=my-supply-chain.duckdns.org bash deploy/oci/setup-oci-vm.sh

# Option B: Also install local Ollama + qwen2.5:3b inside the 12 GB ARM64 VM:
# INSTALL_OLLAMA=true PUBLIC_DOMAIN=my-supply-chain.duckdns.org bash deploy/oci/setup-oci-vm.sh
```

Wait ~2–3 minutes for containers to build and seed `data/enterprise.db`, then open **`https://my-supply-chain.duckdns.org`** (or `http://<OCI_PUBLIC_IP>`).

### Optional: Use Pre-Built Multi-Arch GHCR Images

Once the [GHCR workflow](../../.github/workflows/ghcr.yml) has built `linux/arm64` images (and package visibility is set to Public in GitHub **Packages**):

```bash
docker compose --env-file .env -f deploy/oci/docker-compose.oci.yml pull
docker compose --env-file .env -f deploy/oci/docker-compose.oci.yml up -d
```

### Persistence & Updates

- SQLite data persists permanently on the OCI boot volume under `./data/` (`enterprise.db` and `checkpoints.db`).
- To pull updates from GitHub cleanly:
  ```bash
  git pull origin main
  PUBLIC_DOMAIN=my-supply-chain.duckdns.org docker compose --env-file .env -f deploy/oci/docker-compose.oci.yml up -d --build
  ```
