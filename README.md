# SAP CHAT BOT — Retail & Enterprise Intelligence

<p align="center">
  <strong>AI-Powered SAP Business One Analytics Copilot, Workspace Hub &amp; Live Dashboard Studio</strong>
</p>

<p align="center">
  <img alt="FastAPI" src="https://img.shields.io/badge/Backend-FastAPI-10B981?style=for-the-badge&logo=fastapi&logoColor=white" />
  <img alt="Anthropic Claude" src="https://img.shields.io/badge/AI-Anthropic%20Claude-F59E0B?style=for-the-badge" />
  <img alt="Apache ECharts" src="https://img.shields.io/badge/Dashboards-Apache%20ECharts-10B981?style=for-the-badge" />
  <img alt="SAP HANA" src="https://img.shields.io/badge/Database-SAP%20HANA-0B1714?style=for-the-badge" />
  <img alt="Branch" src="https://img.shields.io/badge/Branch-feature%2Ffinalfix-F59E0B?style=for-the-badge" />
</p>

---

## Overview

**SAP CHAT BOT** transforms natural-language business questions into live **SAP Business One (SAP HANA)** analytical queries, streaming executive summaries, interactive charts, downloadable Excel/PDF reports, and persistent AI-generated dashboards — wrapped in a dark obsidian-emerald-amber **3D animated workspace interface**.

---

## Highlights on `feature/finalfix`

### 1. Unified Dark 3D Animated Interface
- **Split Landing & 3D Login Stage** (`static/index.html`, `static/style.css`, `static/app.js`): Interactive 3D tumbling cube backdrop, perspective grid motion, live retail metric highlight cards, 3D card tilt, and unified `#08090B` / `#10B981` (Emerald) / `#F59E0B` (Amber) styling carried consistently inside the workspace app.
- **Collapsible Navigation Sidebar**: Smoothly collapses to an icon rail (`68px`) without losing active workspace navigation state (`Ctrl+B`), with live voice-to-text microphone input and streaming thinking indicators.

### 2. Category-Wise Workspaces & Scoped Search
- **Workspace Hub & Category Tabs** (`workspace_meta.py`, `middleware.py`): Organize projects under `General`, `Sales`, `Inventory`, `Finance`, `Purchasing`, `Customers`, or custom user categories with descriptions and quick edit modals.
- **Category & Workspace-Scoped Search**: Filter workspaces, chats, and dashboards directly within the active category or focused workspace.
- **Dual Persistence**: Workspace conversation history syncs with SAP HANA (`AI_WS_CONVERSATIONS`, `AI_CONVERSATIONS`), while workspace categories, descriptions, and dashboard snapshots persist reliably in local SQLite (`workspace_meta.db`).

### 3. AI Dashboard Studio (`dashboard_manager.py`, `static/dashboard*.js`)
- **Inline 1-Click Creation Panel**: Preset templates (`Sales Pulse`, `Stock Audit`, `Customer Mix`) or custom prompts with automatic dashboard naming when left blank.
- **Auto-Balanced 12-Column Grid** (`static/dashboard.js`): Evenly distributes KPI cards, pairs side-by-side (`6 + 6`) or asymmetric (`8 + 4`) charts, stretches standalone cards to full width (`12`), and dynamically resizes ECharts canvases via `ResizeObserver`.
- **Clean ECharts Visualizations** (`static/dashboard_charts.js`): Smart `Cr` / `L` axis formatting, anti-overlap category/date rotation, emerald-amber `dataZoom` slider, and interactive cross-filtering across tables and KPIs.
- **Saved-First Loading & Live HANA Refresh**:
  - Opening a saved dashboard renders immediately from stored `dashboardJson` (`GET /api/v1/dashboards/{u_id}/{ws_id}/{dhb_id}/saved`).
  - Clicking **`↻ Refresh Live Data`** (`POST /api/v1/dashboards/{u_id}/{ws_id}/{dhb_id}/refresh`) re-executes every saved SQL query live against SAP HANA (`GetDatas`), updates insights/KPIs while preserving layout, and persists the refreshed snapshot.

### 4. Streaming Copilot & Exports
- **NDJSON Streaming (`POST /api/v1/ask`)**: Real-time token streaming, live SQL tool execution against SAP HANA, automatic Plotly visual generation, and `[BUTTON]` follow-up suggestions.
- **One-Click Exports**: Formatted **Excel (`.xlsx`)** workbooks (`excel_exporter.py`) and standalone **PDF** reports (`pdf_exporter.py`).

---

## Architecture & Project Structure

```text
SAP_B1_CHAT/
├── middleware.py           # FastAPI app, streaming AI copilot, workspace/dashboard routes & static mount
├── auth.py                 # User authentication router (/api/v1/login)
├── config.py               # Company HANA API gateway endpoints & API key config
├── dashboard_manager.py    # AI SQL + dashboard JSON generation, HANA & local SQLite persistence
├── workspace_manager.py    # SAP HANA workspace tree & recent conversation queries
├── workspace_meta.py       # SQLite store (workspace_meta.db) for categories, metadata & ws_dashboards
├── conversation_cache.py   # Standard conversation history & title extraction helpers
├── entity_cache.py         # Background SAP entity dictionary cache & smart spell-check
├── chart_generator.py      # Chat reply visual / Plotly payload builder
├── excel_exporter.py       # Excel export FastAPI router
├── pdf_exporter.py         # PDF report export FastAPI router
├── business_rules.md       # Authoritative SAP B1 tables, UDFs & join rules
├── requirements.txt        # Python dependencies
├── .gitignore              # Excludes venv/, .venv/, env/, .env, *.db, *.pyc, __pycache__/
└── static/
    ├── index.html          # App shell, landing/login view, Workspace Hub & inline dashboard UI
    ├── style.css           # Unified dark obsidian-emerald-amber 3D theme & responsive grids
    ├── app.js              # Auth, 3D animations, streaming chat, voice input & workspace management
    ├── dashboard.js        # DashboardRenderer: KPIs, cross-filtering, tables & grid balancing
    ├── dashboard_charts.js # DashboardCharts: ECharts rendering, Cr/L formatting & ResizeObserver
    ├── dashboard_manager.js# DashboardManager: list/open/saved/refresh & inline create lifecycle
    └── dashboard_api.js    # Fetch client for /api/v1/dashboards/*
```

---

## Quick Start

### 1. Prerequisites
- Python **3.10+** (tested with Python 3.11 on Windows)
- Access to the **SAP HANA Company API Gateway** and an **Anthropic API key**

### 2. Install Dependencies
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Configure `.env`
Create a `.env` file in the project root with your environment settings (never commit `.env` — it is listed in `.gitignore`):

```env
ANTHROPIC_API_KEY=your_anthropic_api_key
CLAUDE_MODEL=claude-sonnet-5-5
CLAUDE_EFFORT_SQL=medium
CLAUDE_EFFORT_ANSWER=low

DB_URL=http://<gateway-host>:<port>/api/GetMethod/
COMPANY_API_KEY=your_company_api_key

HANA_SCHEMA_NAME=PAI_LIVE
HANA_USER_SCHEMA=PAI_AI
HANA_USER_TABLE=AI_USERS
HANA_USER_CONVERSATION=AI_CONVERSATIONS
HANA_WS_CONVERSATION=AI_WS_CONVERSATIONS
HANA_DASHBOARD_TABLE=AI_WS_DASHBOARDS
CONVERSATION_CONTEXT_N=10
```

### 4. Run the Application
```powershell
uvicorn middleware:app --host 127.0.0.1 --port 7093
```
Open **`http://127.0.0.1:7093`** in your browser (`http://127.0.0.1:7093/docs` for Swagger API docs).

---

## Core API Endpoints

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/v1/login` | Authenticate user credentials via `GetUserData` |
| `POST` | `/api/v1/ask` | Stream NDJSON AI copilot answer, SQL metadata, charts & follow-ups |
| `GET` | `/api/v1/chats/{u_id}` | Fetch recent standard chats for a user |
| `GET` | `/api/v1/ws/tree/{u_id}` | Load full workspace tree (categories, chats & dashboards) |
| `POST` | `/api/v1/ws/create` | Create a new categorized workspace |
| `PATCH` | `/api/v1/ws/meta` | Update workspace name, category, or description |
| `POST` | `/api/v1/dashboards/create` | Generate SQL queries, run live data, and build an AI dashboard |
| `GET` | `/api/v1/dashboards/{u_id}/{ws_id}` | List dashboards for a workspace |
| `GET` | `/api/v1/dashboards/{u_id}/{ws_id}/{dhb_id}/saved` | Load saved dashboard JSON snapshot immediately |
| `POST` | `/api/v1/dashboards/{u_id}/{ws_id}/{dhb_id}/refresh` | Re-run saved SQL queries against live SAP HANA and update snapshot |
| `POST` | `/api/v1/clear_cache` | Trigger background refresh of SAP entity RAM dictionary |

---

## Git & Repository Notes

- **Ignored local artifacts** (`.gitignore`): `venv/`, `.venv/`, `env/`, `.env`, `*.db` (`workspace_meta.db`), `*.pyc`, and `__pycache__/`.
- Always push to your feature branch cleanly without virtual environments or `.env` secrets.