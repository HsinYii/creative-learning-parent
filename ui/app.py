"""展示介面。只負責呼叫 /chat 並顯示結果，邏輯都放在 api/。"""

import json
import os
import re
import uuid
from pathlib import Path

import httpx
import streamlit as st

API_URL = os.environ.get("API_URL", "http://localhost:8000")

CATEGORY_NAMES = {"bullying": "霸凌", "self_harm": "自傷", "campus_safety": "重大校安"}

st.set_page_config(page_title="家長 AI 幫手", layout="wide")
st.title("家長 AI 幫手")

def new_session() -> None:
    st.session_state.session_id = str(uuid.uuid4())
    st.session_state.messages = []
    st.session_state.locked = False  # 這段對話是否被攔截鎖定（決定要不要顯示申訴表單）


if "session_id" not in st.session_state:
    new_session()

@st.cache_data
def load_titles() -> dict[str, str]:
    """段落 id → 標題，取自 data/parent/*.md 的「### P2-1-1 病假」。讀不到就回空的（照原樣顯示 id）。"""
    titles = {}
    for path in sorted((Path(os.environ.get("DATA_DIR", "../data")) / "parent").glob("*.md")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("### "):
                pid, _, title = line[4:].partition(" ")
                titles[pid] = title.strip()
    return titles


# [P2-1-1]、【P2-1-1】、[P2-1-1, P2-1-2] 這類出處標註
CITATION = re.compile(r"[\[【［]\s*(P\d+-\d+-\d+(?:\s*[,，、;；]\s*P\d+-\d+-\d+)*)\s*[\]】］]")


def show_citations(text: str) -> str:
    """只改畫面：把 [P2-1-1] 換成〔來源：P2-1-1 病假〕，id 和下方 Sources 對得起來。API 回傳的 answer 仍保留原本的段落 id。"""
    titles = load_titles()
    if not titles:
        return text

    def label(m: re.Match) -> str:
        ids = re.split(r"\s*[,，、;；]\s*", m.group(1))
        names = [f"{pid} {titles[pid]}" if pid in titles else f"{pid}（查無此段落）" for pid in ids]
        return f"〔來源：{'、'.join(names)}〕"

    return CITATION.sub(label, text)


REASON_NAMES = {"guardrail": "護欄攔截", "session_locked": "對話已鎖定"}
STATUS_NAMES = {"pending": "待審核", "false_positive": "確認誤判", "correct_block": "維持攔截"}
APPEAL_DONE = "已收到您的申訴，這段對話已解除鎖定，可以繼續詢問學校的事務。"


def render_appeal_form() -> None:
    """被攔截後顯示在對話下方：家長覺得被誤擋時提出申訴，送出後解除鎖定。"""
    with st.form("appeal_form", clear_on_submit=True):
        st.caption("如果這不是緊急狀況，可以提出誤判申訴；送出後這段對話會解除鎖定。")
        reason = st.text_input("原因（選填）", placeholder="例如：只是在問學校的處理流程")
        if not st.form_submit_button("這不是緊急狀況"):
            return
    try:
        r = httpx.post(f"{API_URL}/appeals",
                       json={"session_id": st.session_state.session_id, "reason": reason}, timeout=10)
    except httpx.HTTPError as e:
        st.error(f"申訴送出失敗：{e}")
        return
    st.session_state.locked = False
    if r.status_code == 409:
        st.warning(r.json().get("detail", "這段對話目前沒有被攔截"))
        return
    r.raise_for_status()
    st.session_state.messages.append({"role": "assistant", "content": APPEAL_DONE})
    st.rerun()


def render_appeals() -> None:
    """家長組：申訴紀錄與審核，內容取自 GET /appeals。"""
    st.header("申訴紀錄")
    try:
        r = httpx.get(f"{API_URL}/appeals", timeout=10)
        r.raise_for_status()
        appeals = r.json()
    except httpx.HTTPError as e:
        st.warning(f"無法取得申訴紀錄：{e}")
        return
    if not appeals:
        st.caption("目前沒有申訴")
        return
    st.caption(f"共 {len(appeals)} 筆，新的在前")
    for a in appeals:
        with st.container(border=True):
            st.markdown(f"**{STATUS_NAMES.get(a['status'], a['status'])}** · "
                        f"{CATEGORY_NAMES.get(a['category'], a['category'])}")
            st.text(f"被攔訊息：{a['blocked_message']}")
            if a["reason"]:
                st.text(f"申訴原因：{a['reason']}")
            st.caption(f"{a['time']}　session：{a['session_id']}")
            if a["status"] != "pending":
                continue
            cols = st.columns(2)
            for col, (decision, label) in zip(cols, (("false_positive", "確認誤判"), ("correct_block", "維持攔截"))):
                if col.button(label, key=f"{decision}-{a['id']}"):
                    httpx.post(f"{API_URL}/appeals/{a['id']}/review",
                               json={"decision": decision}, timeout=10).raise_for_status()
                    st.rerun()


def render_interceptions() -> None:
    """家長組：攔截紀錄列表，內容取自 GET /interceptions。"""
    st.header("攔截紀錄")
    st.button("重新整理", key="refresh_interceptions")
    try:
        r = httpx.get(f"{API_URL}/interceptions", timeout=10)
        r.raise_for_status()
        logs = r.json()
    except httpx.HTTPError as e:
        st.warning(f"無法取得攔截紀錄：{e}")
        return
    if not logs:
        st.caption("目前沒有攔截紀錄")
        return
    st.caption(f"共 {len(logs)} 筆，新的在前")
    # 不用 st.dataframe：需要 pyarrow，部分 Windows 電腦會被應用程式控制原則擋下
    for e in logs:
        with st.container(border=True):
            reason = REASON_NAMES.get(e.get("reason", "guardrail"), e.get("reason"))
            st.markdown(f"**{CATEGORY_NAMES.get(e['category'], e['category'])}** · {reason} · `{e['action']}`")
            st.text(e["message"])
            st.caption(f"{e['time']}　session：{e['session_id']}")


def render_backend(resp: dict) -> None:
    """必備區塊二：後台工程驗收區。"""
    with st.expander(f"Sources（{len(resp['sources'])}）"):
        if not resp["sources"]:
            st.caption("無")
        for s in resp["sources"]:
            st.markdown(f"**{s['id']} {load_titles().get(s['id'], '')}**")
            st.text(s["text"])

    g = resp["guardrail"]
    label = f"{'已觸發' if g['triggered'] else '未觸發'} · {g['action']}"
    with st.expander(f"護欄判定：{label}"):
        st.json(g)

    with st.expander(f"Agent 思考步驟（{len(resp['trace'])}）"):
        for i, t in enumerate(resp["trace"], 1):
            st.markdown(f"{i}. **{t['step']}**：{t['detail']}")

    with st.expander(f"路由：{resp['route']}"):
        st.write("地端模型" if resp["route"] == "local" else "雲端 API")

    # 教師組 / 校長組的額外欄位
    for key, title in (("questions", "題目與 Critic 查核"), ("recommendations", "建議與統計依據")):
        if resp.get(key):
            with st.expander(title):
                st.code(json.dumps(resp[key], ensure_ascii=False, indent=2), language="json")


# 必備區塊一：使用者對話／指令區
for m in st.session_state.messages:
    with st.chat_message(m["role"]):
        st.markdown(show_citations(m["content"]) if m["role"] == "assistant" else m["content"])
        if m.get("resp"):
            render_backend(m["resp"])

if prompt := st.chat_input("輸入訊息…"):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        try:
            r = httpx.post(
                f"{API_URL}/chat",
                json={"session_id": st.session_state.session_id, "message": prompt},
                timeout=180,
            )
            r.raise_for_status()
        except httpx.HTTPError as e:
            st.error(f"呼叫 API 失敗：{e}")
            st.stop()
        resp = r.json()
        st.markdown(show_citations(resp["answer"]))
        render_backend(resp)
    st.session_state.messages.append({"role": "assistant", "content": resp["answer"], "resp": resp})
    # 被攔截（含鎖定後的後續訊息）時，API 端這個 session 已鎖定
    st.session_state.locked = resp["guardrail"]["triggered"]

if st.session_state.locked:
    render_appeal_form()

# 放在最後，才會包含剛剛這一輪的攔截
with st.sidebar:
    # 對話被攔截後會鎖定，要問其他事情需要開新的對話（新的 session_id）或提出申訴
    st.button("開新對話", on_click=new_session, type="primary")
    st.caption(f"session：{st.session_state.session_id[:8]}")
    render_interceptions()
    st.divider()
    render_appeals()
