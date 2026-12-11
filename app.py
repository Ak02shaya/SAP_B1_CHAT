import streamlit as st
import requests
import os
import json
import re
from datetime import datetime, timedelta
from dotenv import load_dotenv
import streamlit.components.v1 as components
#import holidays

load_dotenv()
MIDDLEWARE_BASE_URL = os.getenv("MIDDLEWARE_BASE_URL", "http://localhost:8000")

def get_fresh_chat_id(u_id: int) -> int:
    try:
        r = requests.get(f"{MIDDLEWARE_BASE_URL}/api/v1/next_chat_id/{u_id}", timeout=10)
        if r.status_code == 200:
            return int(r.json().get("chat_id", 1))
        print(f"next_chat_id failed: {r.status_code} {r.text}")
    except Exception as e:
        print(f"next_chat_id error: {e}")

    return int(st.session_state.get("chat_id", 0)) + 1

st.set_page_config(page_title="SAP B1 Copilot", layout="centered")

# --- Auth (Database Sign-In Gate) ---
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False
if "login_attempts" not in st.session_state:
    st.session_state.login_attempts = 0
if "username" not in st.session_state:
    st.session_state.username = None

#---COVERSATION_AUTH---



if not st.session_state.authenticated:
    st.title("🔐 SAP B1 Endpoint Login")

    if st.session_state.login_attempts >= 3:
        st.error("Account locked due to 3 failed attempts. Please contact administrator.")
        st.stop()

    with st.form("login"):
        u = st.text_input("Username")
        p = st.text_input("Password", type="password")

        if st.form_submit_button("Sign In"):
            if not u.strip() or not p:
                st.warning("Please enter both username and password.")
            else:
                try:
                    auth_res = requests.post(
                        f"{MIDDLEWARE_BASE_URL}/api/v1/login",
                        json={"username": u.strip(), "password": p},
                        timeout=15,
                    )
                    #conversation
                    if auth_res.status_code == 200:
                        auth_data = auth_res.json()
                        st.session_state.authenticated = True
                        st.session_state.u_id = auth_data.get("U_ID")
                        st.session_state.username = auth_data.get("username", u.strip())
                        #st.session_state.chat_id = int(datetime.now().timestamp()) #time
                        st.session_state.chat_id = get_fresh_chat_id(st.session_state.u_id) #number based 01 o2
                        st.session_state.ques_id = 1
                        st.session_state.chat_title = None
                        st.session_state.login_attempts = 0
                        st.rerun()

                    elif auth_res.status_code == 401:
                        st.session_state.login_attempts += 1
                        if st.session_state.login_attempts >= 3:
                            st.error("Account locked due to 3 failed attempts. Please contact administrator.")
                        else:
                            st.error(f"Invalid username or password. Attempt {st.session_state.login_attempts} of 3.")
                    else:
                        detail = auth_res.json().get("detail", auth_res.text)
                        st.error(f"Login error ({auth_res.status_code}): {detail}")
                except requests.exceptions.RequestException as e:
                    st.error(f"Cannot reach authentication server: {e}")
    st.stop()


# --- Excel Helpers ---
EXPORT_KEYWORDS = r"\b(excel|xlsx|sheet|spreadsheet|export|download|report|generate|make|create|file)\b"
#EXPORT_KEYWORDS = r"\b(excel|xlsx|sheet|spreadsheet|export|download|downloadable\s+file)\b"
FOLLOWUP_FILLERS = r"\b(excel|xlsx|sheet|spreadsheet|export|download|report|generate|get|make|create|file|previous)\b"


def wants_excel(prompt: str) -> bool:
    """Triggers Excel download if any export/generate keyword is present."""
    return bool(re.search(EXPORT_KEYWORDS, prompt, re.IGNORECASE))


def is_followup_export(prompt: str) -> bool:
    """True ONLY when the message is a pure export command with no new question words."""
    if not wants_excel(prompt):
        return False
    remaining = re.sub(FOLLOWUP_FILLERS, "", prompt.lower())
    remaining = re.sub(r"[^a-z0-9]", "", remaining)
    return len(remaining) == 0

def handle_new_chat():  #for clicking newchat
    #st.session_state.chat_id = int(datetime.now().timestamp())#time
    st.session_state.chat_id = get_fresh_chat_id(st.session_state.u_id)
    st.session_state.ques_id = 1
    st.session_state.chat_title = None
    st.session_state.messages = []

st.sidebar.button("➕ New Chat", on_click=handle_new_chat)

def get_last_captured_sql(messages: list) -> str | None:
    """Finds the most recent SQL query stored in chat history."""
    for m in reversed(messages):
        if m.get("role") == "assistant" and m.get("sql"):
            return m["sql"]
    return None


# --- App UI ---
st.title("💬 SAP Business One Copilot")


def handle_logout():
    """Clears conversation cache on the backend, then resets local session."""
    try:
        requests.post(
            f"{MIDDLEWARE_BASE_URL}/api/v1/clear_conversation",
            json={"session_id": "default"},
            timeout=5,
        )
    except Exception:
        pass
   
    st.session_state.update(
        authenticated=False,
        u_id=None,
        username=None,
        chat_id=None,
        ques_id=1,
        chat_title=None,
        login_attempts=0,
        messages=[],
    )

   # st.session_state.update(
     #   authenticated=False,
       # username=None,
       # login_attempts=0,
       # messages=[],
   # )


if st.session_state.username:
    st.sidebar.caption(f"👤 Signed in as: **{st.session_state.username}**")

st.sidebar.button("Logout", on_click=handle_logout)
st.sidebar.divider()
# --- Project Folders & Excel Workspace ---

# ──────────────────────────────────────────────────────────────
#  Sidebar: Project Folder Explorer (Replaces Project ID +/- Box)
# ──────────────────────────────────────────────────────────────
st.sidebar.markdown("### 📁 Project Excel Workspace")

user_id = int(st.session_state.get("user_id", 1))

# 1. Fetch all active files across all projects for this user
all_user_files: list[dict] = []
try:
    list_res = requests.get(f"{MIDDLEWARE_BASE_URL}/api/list/{user_id}", timeout=15)
    if list_res.status_code == 200:
        all_user_files = list_res.json().get("files", [])
except Exception as exc:
    st.sidebar.warning(f"Could not load project folders: {exc}")

# Group files by PROJECT_ID -> {1: [file1, file2], 2: [file3]}
projects_map: dict[int, list[dict]] = {}
for f in all_user_files:
    pid = int(f.get("PROJECT_ID") or f.get("projectId") or 1)
    projects_map.setdefault(pid, []).append(f)

# Ensure active_project_id exists in session_state (defaults to latest project or 1)
if "active_project_id" not in st.session_state:
    st.session_state.active_project_id = max(projects_map.keys()) if projects_map else 1

# Keep newly created empty project visible until its first file is uploaded
projects_map.setdefault(int(st.session_state.active_project_id), [])

# 2. "+ New Project" button (auto-increments MAX(PROJECT_ID) + 1)
if st.sidebar.button("➕ New Project Folder", use_container_width=True):
    next_pid = max(projects_map.keys(), default=0) + 1
    try:
        nxt_res = requests.get(f"{MIDDLEWARE_BASE_URL}/api/next-project-id/{user_id}", timeout=10)
        if nxt_res.status_code == 200:
            api_next = int(nxt_res.json().get("nextProjectId", next_pid))
            next_pid = max(next_pid, api_next)
    except Exception:
        pass
    st.session_state.active_project_id = next_pid
    st.rerun()

# 3. Render each Project as a clickable folder expander showing its Excel files
for pid in sorted(projects_map.keys()):
    files_in_proj = projects_map[pid]
    is_selected = int(st.session_state.active_project_id) == pid
    folder_badge = "✅ Active" if is_selected else f"{len(files_in_proj)} file(s)"

    with st.sidebar.expander(f"📁 Project {pid}  ({folder_badge})", expanded=is_selected):
        if not is_selected:
            if st.button(f"Select Project {pid}", key=f"select_proj_{pid}", use_container_width=True):
                st.session_state.active_project_id = pid
                st.rerun()

        if files_in_proj:
            for item in files_in_proj:
                fname = item.get("FILE_NAME") or item.get("fileName") or "Unnamed"
                fid = item.get("FILE_ID") or item.get("fileId") or ""
                st.markdown(f"📄 `{fname}` *(ID: {fid})*")
        else:
            st.caption("No files uploaded in this folder yet.")

project_id = int(st.session_state.active_project_id)
st.sidebar.caption(f"Current Workspace: **Project {project_id}**")

# 4. Query Source Selector
query_source = st.sidebar.radio(
    "Query Source",
    ["SAP B1 Live ERP", "Uploaded Project Excel Files"],
    index=1,
)

# 5. Upload Excel / CSV into the currently selected Project Folder
uploaded_file = st.sidebar.file_uploader(
    f"Upload Excel / CSV to Project {project_id}",
    type=["xlsx", "xls", "csv"],
    key=f"uploader_proj_{project_id}",
)

if uploaded_file is not None:
    if st.sidebar.button(f"⬆️ Upload to Project {project_id}", use_container_width=True):
        with st.spinner(f"Ingesting {uploaded_file.name} into Project {project_id}..."):
            up_res = requests.post(
                f"{MIDDLEWARE_BASE_URL}/api/upload-excel",
                data={"userId": user_id, "projectId": project_id},
                files={"file": (uploaded_file.name, uploaded_file.getvalue(), uploaded_file.type)},
                timeout=120,
            )
        if up_res.status_code == 200:
            st.sidebar.success(f"Uploaded {uploaded_file.name} to Project {project_id}!")
            st.rerun()
        else:
            st.sidebar.error(f"Upload failed: {up_res.text}")

#show the title on side
if st.session_state.get("chat_title"):
    st.sidebar.markdown(f"**💬 Current Chat:**\n\n{st.session_state.chat_title}")
else:
    st.sidebar.caption("💬 Current Chat: New Chat")

if "messages" not in st.session_state:
    st.session_state.messages = []


# --- UI Helpers ---
#def render_visual(visual, chart_key: str = "chart_default"):
 #   if not visual:
  #      return
 #   if visual.get("visual_type") == "chart" and visual.get("plotly_fig"):
  #      st.plotly_chart(visual["plotly_fig"], width="stretch", key=chart_key)

def render_visual(visual, chart_key: str = "chart_default"):
    if not visual or visual.get("visual_type") != "chart":
        return

    charts = visual.get("charts") or ([visual["chart"]] if visual.get("chart") else [])
    if charts:
        for idx, ch in enumerate(charts):
            if ch.get("plotly_fig"):
                st.plotly_chart(ch["plotly_fig"], width="stretch", key=f"{chart_key}_{idx}")
    elif visual.get("plotly_fig"):
        st.plotly_chart(visual["plotly_fig"], width="stretch", key=chart_key)

def render_assistant_content(m, is_latest=True, msg_idx=0):
    if m.get("is_clarification"):
        st.warning(m["content"])
    else:
        if m.get("sql"):
            if is_latest:
                with st.expander("🔍 View AI Generated SQL & Routing"):
                    st.write(f"**Tables Routed:** {', '.join(m.get('tables', []))}")
                    st.code(m["sql"], language="sql")
                    if m.get("udfs"):
                        st.write(f"**Custom UDFs Interacted:** {', '.join(m['udfs'])}")
                    else:
                        st.write("**Custom UDFs Interacted:** None")
            else:
                st.markdown("**🔍 AI Generated SQL & Routing:**")
                st.code(m["sql"], language="sql")

        st.markdown(m["content"])

        render_visual(m.get("visual"), chart_key=f"chart_hist_{msg_idx}")

        if m.get("excel_bytes"):
            st.download_button(
                label="📥 Download Full Excel Report (.xlsx)",
                data=m["excel_bytes"],
                file_name=m.get("excel_filename", f"SAP_Report_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"),
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"dl_excel_{msg_idx}",
            )

        if m.get("time_seconds"):
            st.divider()
            col1, col2, col3 = st.columns(3)
            col1.metric("Execution Time", f"{m['time_seconds']} sec")
            col2.metric("Input Tokens", m.get("input_tokens", 0))
            col3.metric("Output Tokens", m.get("output_tokens", 0))


# --- Chat History Display ---
for i, msg in enumerate(st.session_state.messages):
    with st.chat_message(msg["role"]):
        is_latest = i == len(st.session_state.messages) - 1

        if msg["role"] == "assistant" and not is_latest:
            with st.expander("Show Previous Response (SQL & Insight)", expanded=False):
                render_assistant_content(msg, is_latest=False, msg_idx=i)
        else:
            if msg["role"] == "assistant":
                render_assistant_content(msg, is_latest=True, msg_idx=i)
            else:
                st.write(msg["content"])

        if is_latest and msg["role"] == "assistant":
            if msg.get("is_clarification"):
                options_list = msg.get("options", [])
                if options_list:
                    cols = st.columns(len(options_list))
                    for idx, opt in enumerate(options_list):
                        if cols[idx].button(opt, key=f"clarify_{i}_{idx}"):
                            original_query = st.session_state.messages[-2]["content"]
                            st.session_state.messages.append(
                                {"role": "user", "content": f"{original_query} (Use exactly: {opt})"}
                            )
                            st.rerun()

            elif msg.get("follow_ups"):
                st.write("**Suggested Follow-ups:**")
                for idx, q in enumerate(msg["follow_ups"]):
                    if st.button(q, key=f"followup_{i}_{idx}"):
                        st.session_state.messages.append({"role": "user", "content": q})
                        st.rerun()


# --- Chat Input ---
prompt = st.chat_input("Ask about sales, stock, HR, or performance...")
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    st.rerun()


# --- Process Latest User Message ---
if st.session_state.messages and st.session_state.messages[-1]["role"] == "user":
    user_input = st.session_state.messages[-1]["content"]
    if query_source == "Uploaded Project Excel Files":
        with st.chat_message("assistant"):
            with st.spinner("Querying your project Excel sheets..."):
                try:
                    ex_res = requests.post(
                        f"{MIDDLEWARE_BASE_URL}/api/ask-excel",
                        json={
                            "userId": st.session_state.u_id,
                            "projectId": int(project_id),
                            "question": user_input,
                        },
                        timeout=120,
                    )
                    if ex_res.ok:
                        payload = ex_res.json()
                        st.code(payload["sql"], language="sql")
                        st.dataframe(payload["rows"], use_container_width=True)
                        st.caption(
                            f"Rows: {payload['rowCount']} | "
                            f"Time: {payload['timingSeconds']['total']}s | "
                            f"Tokens: {payload['tokenUsage']['totalTokens']}"
                        )
                        st.session_state.messages.append(
                            {
                                "role": "assistant",
                                "content": f"Found **{payload['rowCount']}** matching row(s) from Project {int(project_id)}.",
                                "sql": payload["sql"],
                                "tables": [f"user_{st.session_state.u_id}.duckdb"],
                                "time_seconds": payload["timingSeconds"]["total"],
                                "input_tokens": payload["tokenUsage"]["inputTokens"],
                                "output_tokens": payload["tokenUsage"]["outputTokens"],
                            }
                        )
                    else:
                        st.error(f"Excel Query Error: {ex_res.text}")
                except requests.exceptions.RequestException as e:
                    st.error(f"Backend Connection Error: {e}")
        st.stop()

    # Zero-token fast path: export the previous query directly to Excel without calling Claude
    if is_followup_export(user_input):
        last_sql = get_last_captured_sql(st.session_state.messages[:-1])
        if last_sql:
            with st.chat_message("assistant"):
                with st.spinner("Generating full Excel report from previous query..."):
                    try:
                        prev_question = next(
                            (m["content"] for m in reversed(st.session_state.messages[:-1]) if m.get("role") == "user"),
                            user_input,
                        )
                        exp_res = requests.post(
                            f"{MIDDLEWARE_BASE_URL}/api/v1/export_excel",
                            json={"sql": last_sql, "question": prev_question},
                            timeout=120,
                        )
                        if exp_res.status_code == 200:
                            st.session_state.messages.append(
                                {
                                    "role": "assistant",
                                    "content": "📥 Your full Excel report is ready to download below.",
                                    "sql": last_sql,
                                    "tables": ["Exported from previous query"],
                                    "excel_bytes": exp_res.content,
                                    "excel_filename": f"SAP_Report_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
                                }
                            )
                            st.rerun()
                        else:
                            st.error("No data available to export to Excel.")
                            st.stop()
                    except requests.exceptions.RequestException as e:
                        st.error(f"Excel export failed: {e}")
                        st.stop()

    with st.chat_message("assistant"):
        sql_placeholder = st.empty()
        insight_placeholder = st.empty()
        visual_placeholder = st.empty()
        metrics_placeholder = st.empty()

        full_response = ""
        is_clarification = False
        options = []
        captured_sql = None
        captured_tables = []
        captured_visual = None
        captured_udfs = []
        captured_time = None
        captured_in_tokens = None
        captured_out_tokens = None
        has_backend_error = False

        with st.spinner("Analyzing intent and generating SQL..."):
            try:
                res = requests.post(   #conversation
                f"{MIDDLEWARE_BASE_URL}/api/v1/ask",
                json={
                    "question": user_input,
                    "u_id": st.session_state.u_id,
                    "chat_id": st.session_state.chat_id,
                    "ques_id": st.session_state.ques_id,
                    "chat_title": st.session_state.chat_title,
                },
                stream=True,
                timeout=120,
            )
                res.raise_for_status()

                for line in res.iter_lines(chunk_size=1):
                    if line:
                        try:
                            chunk = json.loads(line.decode("utf-8"))
                        except json.JSONDecodeError:
                            has_backend_error = True
                            st.error("Received an invalid response format from the server.")
                            break

                        if chunk["type"] == "metadata":
                            captured_sql = chunk.get("sql")
                            captured_tables = chunk.get("tables", [])
                            captured_udfs = chunk.get("udfs", [])
                            with sql_placeholder.expander("🔍 View AI Generated SQL & Routing"):
                                st.write(f"**Tables Routed:** {', '.join(captured_tables)}")
                                st.code(captured_sql, language="sql")
                                if captured_udfs:
                                    st.write(f"**Custom UDFs Interacted:** {', '.join(captured_udfs)}")
                                else:
                                    st.write("**Custom UDFs Interacted:** None")

                        elif chunk["type"] == "clarification_menu":
                            is_clarification = True
                            full_response = chunk.get("message", "Please clarify:")
                            options = chunk.get("options", [])
                            insight_placeholder.warning(full_response)
                            break
                        
                        elif chunk["type"] == "chat_title": #return the title on sidebar
                            st.session_state.chat_title = chunk.get("title")

                        elif chunk["type"] == "chunk":
                            full_response += chunk["text"]
                            insight_placeholder.markdown(f"{full_response}▌")

                        elif chunk["type"] == "visual":
                            captured_visual = chunk.get("visual")
                            with visual_placeholder.container():
                                render_visual(captured_visual, chart_key=f"chart_live_{len(st.session_state.messages)}")

                        elif chunk["type"] == "metrics":
                            captured_time = chunk.get("time_seconds")
                            captured_in_tokens = chunk.get("input_tokens")
                            captured_out_tokens = chunk.get("output_tokens")
                            with metrics_placeholder.container():
                                st.divider()
                                col1, col2, col3 = st.columns(3)
                                col1.metric("Execution Time", f"{captured_time} sec")
                                col2.metric("Input Tokens", captured_in_tokens)
                                col3.metric("Output Tokens", captured_out_tokens)

                        elif chunk["type"] == "error":
                            st.error(chunk["text"])
                            has_backend_error = True
                            break

                if has_backend_error:
                    st.stop()

                follow_ups = []
                excel_bytes = None
                excel_filename = None

                if not is_clarification:
                    raw_lines = full_response.split("\n")
                    clean_lines = []
                    for line in raw_lines:
                        if "[BUTTON]" in line:
                            follow_ups.append(line.replace("[BUTTON]", "").strip())
                        else:
                            clean_lines.append(line)

                    full_response = "\n".join(clean_lines).strip()
                    insight_placeholder.markdown(full_response)

                    if captured_sql and wants_excel(user_input):
                        with st.spinner("Generating full Excel report..."):
                            try:
                                exp_res = requests.post(
                                    f"{MIDDLEWARE_BASE_URL}/api/v1/export_excel",
                                    json={"sql": captured_sql, "question": user_input},
                                    timeout=120,
                                )
                                if exp_res.status_code == 200:
                                    excel_bytes = exp_res.content
                                    excel_filename = f"SAP_Report_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
                                else:
                                    st.warning("No data available to export to Excel.")
                            except requests.exceptions.RequestException as e:
                                st.warning(f"Excel export failed: {e}")

                msg_data = {
                    "role": "assistant",
                    "content": full_response,
                    "sql": captured_sql,
                    "tables": captured_tables,
                    "visual": captured_visual,
                    "udfs": captured_udfs,
                    "time_seconds": captured_time,
                    "input_tokens": captured_in_tokens,
                    "output_tokens": captured_out_tokens,
                }
                if excel_bytes:
                    msg_data["excel_bytes"] = excel_bytes
                    msg_data["excel_filename"] = excel_filename
                if is_clarification:
                    msg_data["is_clarification"] = True
                    msg_data["options"] = options
                elif follow_ups:
                    msg_data["follow_ups"] = follow_ups

                #st.session_state.messages.append(msg_data)
                st.session_state.messages.append(msg_data)
                if not is_clarification: #ambigious question is not counted
                    st.session_state.ques_id += 1 #increment the question id
                st.rerun()

            except requests.exceptions.RequestException as e:
                st.error(f"Backend Connection Error: {e}")