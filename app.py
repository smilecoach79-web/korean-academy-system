import html
import altair as alt
import streamlit as st
import re
import pandas as pd
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime

# [수정 7] 서버(Streamlit Cloud)는 영국 기준 시간(UTC)으로 돌아가므로 한국 시간으로 고정
KST = timezone(timedelta(hours=9))


def today_kst():
    return datetime.now(KST).date()
from sqlalchemy import create_engine, text, event, exc
import time as time_mod

# ----------------- DB 연결 설정 (Supabase PostgreSQL) -----------------
st.set_page_config(page_title="국어 전문 학생 종합 관리 시스템", layout="wide")

try:
    DB_URL = st.secrets["database"]["url"]
    ADMIN_PW = st.secrets["passwords"]["admin"]
except Exception:
    st.error("보안 설정(secrets.toml)을 찾을 수 없습니다. .streamlit/secrets.toml 파일을 확인해 주세요.")
    st.stop()


# [수정 65] 빠르게: 데이터베이스(서울)와 앱 서버(미국)가 멀어서, 같은 내용을 다시 묻지 않도록 기억해 둠
#   - 표(테이블)마다 '고친 횟수'를 세고, 그 표를 고치면 그 표를 쓰는 기억만 새로 불러옴
#   - 그래서 저장하면 바뀐 내용은 바로 보이고, 안 바뀐 표는 다시 묻지 않음
DB_TABLES = ["members", "attendance", "scores", "logs", "classes", "class_schedules", "class_members",
             "class_events", "student_tasks", "lessons"]
_TBL_RE = re.compile(r"\b(" + "|".join(DB_TABLES) + r")\b")


@st.cache_resource
def table_versions():
    return {t: 0 for t in DB_TABLES}


# [수정 5] 화면을 누를 때마다 DB 연결을 새로 만들지 않도록, 연결은 한 번만 만들어 재사용
@st.cache_resource
def get_engine():
    # 연결 확인(SELECT 1)을 매번 하면 그때마다 서울까지 한 번 더 다녀와야 해서,
    # 30초 넘게 쉬었던 연결만 확인하고 끊겼으면 새로 연결함
    eng = create_engine(DB_URL, pool_pre_ping=False, pool_recycle=600)
    vers = table_versions()

    @event.listens_for(eng, "checkin")
    def _mark_idle(dbapi_conn, rec):
        rec.info["last_used"] = time_mod.time()

    @event.listens_for(eng, "checkout")
    def _ping_if_idle(dbapi_conn, rec, proxy):
        if time_mod.time() - rec.info.get("last_used", 0) > 30:
            try:
                cur = dbapi_conn.cursor()
                cur.execute("SELECT 1")
                cur.close()
                dbapi_conn.rollback()
            except Exception:
                raise exc.DisconnectionError()

    @event.listens_for(eng, "before_cursor_execute")
    def _bump_on_write(conn, cursor, statement, parameters, context, executemany):
        head = statement.lstrip()[:12].upper()
        if head.startswith(("INSERT", "UPDATE", "DELETE", "ALTER", "CREATE", "DROP", "TRUNCATE")):
            for t_ in set(_TBL_RE.findall(statement)):
                vers[t_] += 1
    return eng


engine = get_engine()


@st.cache_data(ttl=900, max_entries=600, show_spinner=False)
def _cached_read(sql_str, params_key, vers_key):
    with engine.connect() as c_:
        return pd.read_sql_query(text(sql_str), c_, params=dict(params_key))


def rq(sql, conn=None, params=None):
    """[수정 65] pd.read_sql_query 대신: 같은 질문은 기억해 둔 답을 씀 (쓰는 표가 바뀌면 다시 물음)"""
    s_ = str(sql)
    vers = table_versions()
    vkey = tuple(sorted((t_, vers[t_]) for t_ in set(_TBL_RE.findall(s_))))
    pkey = tuple(sorted((k_, str(v_) if not isinstance(v_, (int, float, str, bool, type(None))) else v_)
                        for k_, v_ in (params or {}).items()))
    return _cached_read(s_, pkey, vkey)


# [수정 5] 테이블 확인도 앱이 처음 켜질 때 한 번만 실행
@st.cache_resource
def init_db():
    with engine.begin() as conn:
        # 1. 학생 테이블
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS members (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                group_name TEXT,
                contact TEXT,
                notes TEXT,
                status TEXT DEFAULT '재원'
            );
        """))
        # [수정 2] 이미 만들어진 테이블에도 재원/퇴원(status) 칸이 없으면 추가
        conn.execute(text("ALTER TABLE members ADD COLUMN IF NOT EXISTS status TEXT DEFAULT '재원';"))

        # 2. 출결 테이블
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS attendance (
                id SERIAL PRIMARY KEY,
                member_id INTEGER REFERENCES members (id) ON DELETE CASCADE,
                event_date TEXT,
                status TEXT
            );
        """))
        # 3. 국어 성적 테이블 (통합 공통국어 체제)
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS scores (
                id SERIAL PRIMARY KEY,
                member_id INTEGER REFERENCES members (id) ON DELETE CASCADE,
                record_date TEXT,
                category TEXT,
                score REAL,
                feedback TEXT,
                reading_score REAL DEFAULT 0,
                literature_score REAL DEFAULT 0,
                grammar_score REAL DEFAULT 0,
                wrong_questions TEXT DEFAULT ''
            );
        """))
        # 4. 상담 일지 테이블
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS logs (
                id SERIAL PRIMARY KEY,
                member_id INTEGER REFERENCES members (id) ON DELETE CASCADE,
                log_date TEXT,
                topic TEXT,
                details TEXT
            );
        """))
        # [수정 12] 반 / 수업 시간 / 반 학생 테이블
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS classes (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                grade TEXT,
                notes TEXT,
                active BOOLEAN DEFAULT TRUE
            );
        """))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS class_schedules (
                id SERIAL PRIMARY KEY,
                class_id INTEGER REFERENCES classes (id) ON DELETE CASCADE,
                weekday INTEGER NOT NULL,      -- 0=월 ... 6=일
                start_time TEXT NOT NULL,      -- 'HH:MM'
                end_time TEXT NOT NULL
            );
        """))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS class_members (
                class_id INTEGER REFERENCES classes (id) ON DELETE CASCADE,
                member_id INTEGER REFERENCES members (id) ON DELETE CASCADE,
                PRIMARY KEY (class_id, member_id)
            );
        """))
        # 출결이 어느 반 수업인지 기록 (반을 지워도 출결 기록은 남도록 SET NULL)
        conn.execute(text("ALTER TABLE attendance ADD COLUMN IF NOT EXISTS class_id INTEGER REFERENCES classes (id) ON DELETE SET NULL;"))
        # [수정 21] 시험 종류별 성적: 기존 성적은 자동으로 '모의고사'로 분류됨
        for col_sql in [
            "exam_type TEXT DEFAULT '모의고사'", "max_score REAL DEFAULT 100", "grade TEXT DEFAULT ''",
            "percentile REAL", "exam_scope TEXT DEFAULT ''", "school_term TEXT DEFAULT ''",
            "objective_score REAL", "essay_score REAL", "school_avg REAL",
            "class_id INTEGER REFERENCES classes (id) ON DELETE SET NULL", "quiz_format TEXT DEFAULT ''",
        ]:
            conn.execute(text(f"ALTER TABLE scores ADD COLUMN IF NOT EXISTS {col_sql};"))
        # [수정 30] 학부모 연락처 / 상담 대상·방법·다시 연락할 날
        for col_sql in ["parent_contact TEXT DEFAULT ''", "parent_relation TEXT DEFAULT ''"]:
            conn.execute(text(f"ALTER TABLE members ADD COLUMN IF NOT EXISTS {col_sql};"))
        for col_sql in ["target TEXT DEFAULT ''", "method TEXT DEFAULT ''", "followup_date TEXT",
                        "followup_note TEXT DEFAULT ''", "followup_done BOOLEAN DEFAULT FALSE"]:
            conn.execute(text(f"ALTER TABLE logs ADD COLUMN IF NOT EXISTS {col_sql};"))
        # [수정 27] 보강·휴강 일정 (정규 시간표와 별개로 특정 날짜에만)
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS class_events (
                id SERIAL PRIMARY KEY,
                class_id INTEGER REFERENCES classes (id) ON DELETE CASCADE,
                event_date TEXT NOT NULL,
                kind TEXT NOT NULL,            -- '보강' 또는 '휴강'
                start_time TEXT,
                end_time TEXT,
                memo TEXT DEFAULT ''
            );
        """))
        # [수정 56] 학생 할 일: 개별 보강 · 재시험 · 과제 재제출 같은 '학생과의 약속'
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS student_tasks (
                id SERIAL PRIMARY KEY,
                member_id INTEGER REFERENCES members (id) ON DELETE CASCADE,
                kind TEXT NOT NULL,             -- '개별 보강' / '재시험' / '과제 재제출' / '기타'
                due_date TEXT NOT NULL,
                start_time TEXT,
                memo TEXT DEFAULT '',
                class_id INTEGER REFERENCES classes (id) ON DELETE SET NULL,
                origin_date TEXT,               -- 개별 보강이면 결석했던 날
                done BOOLEAN DEFAULT FALSE,
                done_date TEXT
            );
        """))
        # [수정 57] 개별 보강 방식 (대면 / 동영상 / 자료 제공)
        conn.execute(text("ALTER TABLE student_tasks ADD COLUMN IF NOT EXISTS method TEXT DEFAULT '';"))
        # [수정 25] 출결과 함께 과제 검사 결과 (완료 / 미흡 / 안 함)
        conn.execute(text("ALTER TABLE attendance ADD COLUMN IF NOT EXISTS homework_status TEXT DEFAULT '';"))
        # [수정 19] 수업 일지: 반 + 날짜마다 수업 내용, 과제, 제출일
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS lessons (
                id SERIAL PRIMARY KEY,
                class_id INTEGER REFERENCES classes (id) ON DELETE CASCADE,
                lesson_date TEXT NOT NULL,
                content TEXT,
                homework TEXT,
                due_date TEXT,
                notes TEXT,
                UNIQUE (class_id, lesson_date)
            );
        """))
    return True


init_db()

WEEKDAYS = "월화수목금토일"

# [수정 21] 시험 종류
EXAM_TYPES = ["모의고사", "학교 내신", "수업 테스트", "기타"]
EXAM_ICONS = {"모의고사": "📊", "학교 내신": "🏫", "수업 테스트": "✏️", "기타": "📁"}
EXAM_HELP = {
    "모의고사": "독서와 작문·문학·화법과 언어 점수와 등급·백분위를 기록해요.",
    "학교 내신": "중간·기말고사 점수와 시험 범위, 객관식·서술형, 등급·성취도를 기록해요.",
    "수업 테스트": "OX·빈칸·단답 테스트를 반 학생 전체 표로 한 번에 입력해요. 맞은 개수만 적으면 정답률이 자동 계산돼요.",
    "기타": "사설 모의고사, 단원평가 등 점수와 만점만 기록해요.",
}
HW_OPTIONS = ["-", "완료", "미흡", "안 함", "검사 생략"]   # [수정 25] 과제 검사 / [수정 62] 검사 생략
HW_CHECKED = ["완료", "미흡", "안 함"]   # 실제로 검사한 것만 (완료율 계산용)
LOG_TARGETS = ["학생", "학부모", "둘 다"]       # [수정 30] 상담 대상
LOG_METHODS = ["대면", "전화", "문자·카톡"]     # [수정 30] 상담 방법
PARENT_RELS = ["-", "어머니", "아버지", "보호자"]
SCHOOL_TERMS = ["1학기 중간", "1학기 기말", "2학기 중간", "2학기 기말"]
QUIZ_FORMATS = ["OX", "빈칸", "단답", "혼합"]
SCORE_DEFAULTS = dict(feedback="", reading_score=None, literature_score=None, grammar_score=None,
                      wrong_questions="", max_score=100.0, grade="", percentile=None, exam_scope="",
                      school_term="", objective_score=None, essay_score=None, school_avg=None,
                      class_id=None, quiz_format="")


def trend_chart(d, ycols, y_title, y_max=None):
    """성적 추이 그래프: 가로 날짜 라벨 + 점마다 점수 표시 [수정 21]"""
    d = d.copy()
    d["x"] = [f"{r[5:].replace('-', '/')}" for r in d["record_date"]]
    # 같은 날 여러 시험이 있으면 라벨이 겹치지 않게 번호를 붙임
    seen = {}
    xs = []
    for x in d["x"]:
        seen[x] = seen.get(x, 0) + 1
        xs.append(x if seen[x] == 1 else f"{x}({seen[x]})")
    d["x"] = xs
    long = d.melt(id_vars=["x", "category"], value_vars=ycols, var_name="구분", value_name="값").dropna(subset=["값"])
    x_enc = alt.X("x:N", sort=list(d["x"]), title=None,
                  axis=alt.Axis(labelAngle=0, labelFontSize=11, labelLimit=80))
    y_scale = alt.Scale(domain=[0, y_max]) if y_max else alt.Scale(zero=True)
    y_enc = alt.Y("값:Q", title=y_title, scale=y_scale)
    color = alt.Color("구분:N", legend=alt.Legend(orient="top", title=None) if len(ycols) > 1 else None,
                      scale=alt.Scale(range=["#e63c3c", "#8b93a7"]))
    tip = [alt.Tooltip("x:N", title="날짜"), alt.Tooltip("category:N", title="시험"), alt.Tooltip("값:Q", title=y_title)]
    base = alt.Chart(long).encode(x=x_enc, y=y_enc, color=color, tooltip=tip)
    chart = (base.mark_line(point=alt.OverlayMarkDef(size=60), strokeWidth=2.5)
             + base.mark_text(dy=-12, fontSize=11, fontWeight="bold").encode(text=alt.Text("값:Q", format=".0f")))
    st.altair_chart(chart.properties(height=260), width="stretch")


NO_HW_WORDS = {"없음", "없다", "없어요", "과제없음", "숙제없음", "x", "-", "--", "x표", "none", "no", "無", "ㄴ", "0"}


def is_real_hw(v):
    """[수정 61] '없음.'처럼 과제가 없다는 뜻으로 적은 것은 과제로 보지 않음"""
    t = re.sub(r"[\s.。!~·,]", "", sv(v)).lower()
    return bool(t) and t not in NO_HW_WORDS


def sv(v, default=""):
    """[수정 24] 데이터베이스의 빈 칸(None, nan)을 안전하게 글자로 바꾸기"""
    if v is None:
        return default
    try:
        if pd.isna(v):
            return default
    except (TypeError, ValueError):
        pass
    v = str(v)
    return v if v.strip() else default


SESSION_COLS = ["date", "class_id", "name", "start_time", "end_time", "kind", "memo", "canceled", "event_id"]


def load_sessions(start_d, end_d):
    """[수정 27] 날짜별 실제 수업 = 정규 시간표 + 보강 (휴강은 canceled=True로 표시)"""
    with engine.connect() as conn:
        reg = rq("""
            SELECT s.class_id, c.name, s.weekday, s.start_time, s.end_time
            FROM class_schedules s JOIN classes c ON c.id = s.class_id WHERE c.active
        """, conn)
        ev = rq(text("""
            SELECT e.id AS event_id, e.class_id, c.name, e.event_date, e.kind, e.start_time, e.end_time, e.memo
            FROM class_events e JOIN classes c ON c.id = e.class_id
            WHERE c.active AND e.event_date BETWEEN :a AND :b
        """), conn, params={"a": str(start_d), "b": str(end_d)})
    rows = []
    d = start_d
    while d <= end_d:
        ds = str(d)
        day_ev = ev[ev["event_date"] == ds]
        cancels = day_ev[day_ev["kind"] == "휴강"]
        for r in reg[reg["weekday"] == d.weekday()].itertuples():
            cx = cancels[cancels["class_id"] == r.class_id]
            rows.append(dict(date=ds, class_id=int(r.class_id), name=r.name, start_time=r.start_time,
                             end_time=r.end_time, kind="정규", memo=sv(cx.iloc[0]["memo"]) if not cx.empty else "",
                             canceled=not cx.empty, event_id=int(cx.iloc[0]["event_id"]) if not cx.empty else None))
        for r in day_ev[day_ev["kind"] == "보강"].itertuples():
            rows.append(dict(date=ds, class_id=int(r.class_id), name=r.name, start_time=sv(r.start_time),
                             end_time=sv(r.end_time), kind="보강", memo=sv(r.memo), canceled=False,
                             event_id=int(r.event_id)))
        d += timedelta(days=1)
    out = pd.DataFrame(rows, columns=SESSION_COLS)
    # [수정 39] 수업이 없는 날(빈 목록)에도 '휴강 여부'가 참/거짓 칸이 되도록 고정
    #           (안 그러면 걸러내기가 '칸 고르기'로 잘못 동작해서 오류가 남)
    out["canceled"] = out["canceled"].astype(bool)
    if out.empty:
        return out
    return out.sort_values(["date", "start_time", "name"]).reset_index(drop=True)


def find_missed_records(today, days=14):
    """[수정 40] 최근 2주 지난 수업 중 출결·수업 내용·과제 검사가 빠진 날 찾기
    - 오늘은 아직 수업 전일 수 있으니 어제까지만
    - 반마다 '처음 기록한 날'부터만 봄 (프로그램을 쓰기 전 날짜까지 쏟아지지 않게)"""
    start = today - timedelta(days=days)
    end = today - timedelta(days=1)
    if end < start:
        return pd.DataFrame()
    sess = load_sessions(start, end)
    if sess.empty:
        return pd.DataFrame()
    sess = sess[~sess["canceled"].astype(bool)]
    if sess.empty:
        return pd.DataFrame()
    with engine.connect() as conn:
        first_rec = rq("""
            SELECT class_id, MIN(d) AS first_d FROM (
                SELECT class_id, event_date AS d FROM attendance WHERE class_id IS NOT NULL
                UNION ALL SELECT class_id, lesson_date AS d FROM lessons
            ) x GROUP BY class_id
        """, conn)
        att = rq(text("""
            SELECT class_id, event_date, COUNT(*) AS n,
                   SUM(CASE WHEN COALESCE(homework_status, '') <> '' THEN 1 ELSE 0 END) AS n_hw
            FROM attendance WHERE class_id IS NOT NULL AND event_date BETWEEN :a AND :b
            GROUP BY class_id, event_date
        """), conn, params={"a": str(start), "b": str(end)})
        les = rq(text("""
            SELECT class_id, lesson_date FROM lessons
            WHERE lesson_date BETWEEN :a AND :b
              AND (COALESCE(content, '') <> '' OR COALESCE(homework, '') <> '')
        """), conn, params={"a": str(start), "b": str(end)})
        due = rq(text("""
            SELECT class_id, due_date, homework FROM lessons
            WHERE due_date BETWEEN :a AND :b AND COALESCE(homework, '') <> ''
        """), conn, params={"a": str(start), "b": str(end)})
        roster_n = rq("""
            SELECT cm.class_id, COUNT(*) AS n FROM class_members cm JOIN members m ON m.id = cm.member_id
            WHERE m.status = '재원' OR m.status IS NULL GROUP BY cm.class_id
        """, conn)
    first_map = dict(zip(first_rec["class_id"], first_rec["first_d"]))
    att_map = {(int(c), d): (int(n), int(h)) for c, d, n, h in zip(att["class_id"], att["event_date"], att["n"], att["n_hw"])}
    les_set = {(int(c), d) for c, d in zip(les["class_id"], les["lesson_date"])}
    due_map = {(int(c), d): hw for c, d, hw in zip(due["class_id"], due["due_date"], due["homework"]) if is_real_hw(hw)}
    roster_map = dict(zip(roster_n["class_id"], roster_n["n"]))
    rows = []
    for r in sess.itertuples():
        cid, d = int(r.class_id), r.date
        fd = first_map.get(cid)
        if not fd or d < fd:          # 이 반을 기록하기 시작한 날 이전은 건너뜀
            continue
        issues = []
        if roster_map.get(cid, 0) > 0 and (cid, d) not in att_map:
            issues.append("📅 출결")
        if (cid, d) not in les_set:
            issues.append("📖 수업 내용")
        if (cid, d) in due_map and (cid, d) in att_map and att_map[(cid, d)][1] == 0:
            issues.append("📝 과제 검사")
        if issues:
            # [수정 60] 같은 날 같은 반 수업이 둘(보강+정규)이면 한 줄로 합침 — 기록은 하루 단위라서
            prev_ = next((x for x in rows if x["class_id"] == cid and x["date"] == d), None)
            if prev_:
                prev_["start_time"] = f"{prev_['start_time']} · {r.start_time}"
                if prev_["kind"] != r.kind:
                    prev_["kind"] = "보강+정규"
                if r.kind == "보강" and r.event_id is not None and not pd.isna(r.event_id):
                    prev_["event_id"] = r.event_id
                continue
            rows.append(dict(date=d, class_id=cid, name=r.name, start_time=r.start_time, kind=r.kind,
                             event_id=r.event_id, issues=issues, hw=due_map.get((cid, d), "")))
    return pd.DataFrame(rows)


def go_record_date(class_name, d_str):
    """놓친 기록 → 그 반·그 날짜로 맞춰진 출결·수업 기록 화면"""
    st.session_state["menu"] = MENU_ATT
    st.session_state["bulk_class"] = class_name
    st.session_state["bulk_date"] = datetime.strptime(d_str, "%Y-%m-%d").date()
    st.session_state["_att_nav"] = True     # [수정 59] 버튼으로 왔으니 반·날짜를 그대로 둠


def mark_no_class(class_id, d_str, kind, event_id, name):
    """'이 날 수업 없었음': 정규 수업이면 휴강으로 기록, 보강이면 보강 일정을 지움"""
    has_ev = event_id is not None and not pd.isna(event_id)
    with engine.begin() as conn:
        if kind in ("보강", "보강+정규") and has_ev:
            conn.execute(text("DELETE FROM class_events WHERE id = :id"), {"id": int(event_id)})
        if kind != "보강" or not has_ev:
            conn.execute(text("""
                INSERT INTO class_events (class_id, event_date, kind, memo)
                VALUES (:c, :d, '휴강', '놓친 기록에서 수업 없었음으로 처리')
            """), {"c": int(class_id), "d": d_str})
    dd = datetime.strptime(d_str, "%Y-%m-%d").date()
    st.session_state["flash"] = f"🚫 {dd.month}/{dd.day} {name} 수업 없었음으로 처리했어요."


def skip_hw_check(class_id, d_str, name):
    """[수정 62] 과제는 있었지만 그날 검사하지 않고 넘어감 → '검사 생략'으로 남김 (완료율에는 안 들어감)"""
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE attendance SET homework_status = '검사 생략'
            WHERE class_id = :c AND event_date = :d AND COALESCE(homework_status, '') = ''
        """), {"c": int(class_id), "d": d_str})
    dd = datetime.strptime(d_str, "%Y-%m-%d").date()
    st.session_state["flash"] = f"📝 {dd.month}/{dd.day} {name} 과제는 '검사 생략'으로 남겼어요."


def mock_total(r, l, g, total):
    """[수정 49] 모의고사 총점 정하기 — 과목 점수는 아는 것만, 모르면 빈칸
    돌려주는 값: (총점, 문제 있을 때 안내 문구)"""
    filled = [x for x in (r, l, g) if x is not None]
    if total is not None and filled and sum(filled) == 0:
        filled = []          # 총점은 있는데 과목이 전부 0 → 모르는 것으로 봄
    if total is None:
        if len(filled) == 3:
            return sum(filled), ""
        if not filled:
            return None, "총점이나 과목 점수를 입력해 주세요."
        return None, "과목 점수를 다 모르면 총점을 적어 주세요. (아는 과목만 적고 총점은 따로)"
    if filled and sum(filled) > total:
        return None, f"적은 과목 점수 합계({sum(filled):g}점)가 총점({total:g}점)보다 커요."
    if len(filled) == 3 and abs(sum(filled) - total) > 0.01:
        return None, f"세 과목 합계({sum(filled):g}점)와 총점({total:g}점)이 달라요. 총점을 비우면 합계로 저장돼요."
    if total == 0:
        return None, "총점이 0점이에요. 점수를 입력했는지 확인해 주세요."
    return total, ""


def fmt_score(score, max_score):
    """84 / 100 처럼 점수 표시"""
    if score is None or pd.isna(score):
        return "-"
    mx = 100 if max_score is None or pd.isna(max_score) else max_score
    return f"{float(score):g} / {float(mx):g}"
STATUS_OPTIONS = ["출석", "지각", "결석", "보강완료"]


def schedule_text(rows):
    """수업 시간 여러 줄을 '토 20:30~22:00 · 일 12:30~14:00' 형태로"""
    return " · ".join(f"{WEEKDAYS[int(r.weekday)]} {r.start_time}~{r.end_time}" for r in rows.itertuples())


def md(text_):
    """화면 글자(마크다운)에서 '~' 두 개가 취소선으로 바뀌지 않게 막기"""
    return text_.replace("~", "\\~")

# [수정 4] 입력 화면(출결·성적·상담)에서 쓸 '재원생만' 조건
ACTIVE_ONLY = "WHERE status = '재원' OR status IS NULL"

# ----------------- 관리자 로그인 보안 -----------------
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False

if not st.session_state.logged_in:
    # [수정 17] 로그인 화면: 가운데 카드 형태로 정돈
    st.markdown("""
    <style>
    /* 로그인 화면에서는 사이드바 숨기고 배경을 은은하게 */
    section[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"] { display: none; }
    [data-testid="stApp"] { background: linear-gradient(160deg, #fff5f5 0%, #f4f6fb 45%, #eef1f8 100%); }
    /* 가운데 카드 (신버전/구버전 Streamlit 모두) */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .login-head),
    [data-testid="stVerticalBlockBorderWrapper"]:has(.login-head) {
        background: #ffffff;
        border-radius: 20px !important;
        border: 1px solid #e3e6ee !important;
        box-shadow: 0 18px 40px rgba(30, 40, 70, 0.10), 0 2px 6px rgba(30, 40, 70, 0.05);
        padding: 28px 24px 20px 24px !important;
    }
    .login-head { text-align: center; margin: 8px 0 4px 0; }
    .login-logo {
        width: 72px; height: 72px; margin: 0 auto 14px auto; border-radius: 20px;
        display: flex; align-items: center; justify-content: center; font-size: 38px;
        background: linear-gradient(180deg, #ff6b6b 0%, #e63c3c 100%);
        box-shadow: 0 4px 0 #a82424, 0 8px 16px rgba(230, 60, 60, 0.30);
    }
    .login-title { font-size: 1.55rem; font-weight: 800; color: #262730; letter-spacing: -0.02em; }
    .login-sub { font-size: 0.92rem; color: #808495; margin-top: 4px; }
    .login-date {
        display: inline-block; margin-top: 14px; padding: 5px 14px; border-radius: 999px;
        background: #f1f3f8; color: #5f6475; font-size: 0.85rem;
    }
    .login-foot { text-align: center; color: #a3a8b8; font-size: 0.78rem; margin: 4px 0 2px 0; }
    /* 로그인 버튼도 메뉴처럼 입체감 있게 */
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .login-head) [data-testid="stFormSubmitButton"] button,
    [data-testid="stVerticalBlockBorderWrapper"]:has(.login-head) [data-testid="stFormSubmitButton"] button {
        background: linear-gradient(180deg, #ff6b6b 0%, #e63c3c 100%);
        border: 1px solid #c92f2f; color: #ffffff; font-weight: 700;
        padding: 10px 0; border-radius: 12px;
        box-shadow: 0 4px 0 #a82424, 0 6px 12px rgba(230, 60, 60, 0.25);
        transition: transform 0.08s, box-shadow 0.08s;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .login-head) [data-testid="stFormSubmitButton"] button:active,
    [data-testid="stVerticalBlockBorderWrapper"]:has(.login-head) [data-testid="stFormSubmitButton"] button:active {
        transform: translateY(3px); box-shadow: 0 1px 0 #a82424;
    }
    [data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .login-head) [data-testid="stForm"],
    [data-testid="stVerticalBlockBorderWrapper"]:has(.login-head) [data-testid="stForm"] { border: none; padding: 0; }
    </style>
    """, unsafe_allow_html=True)

    t = today_kst()
    st.write("")
    st.write("")
    _, mid, _ = st.columns([1, 1.15, 1])
    with mid:
        with st.container(border=True):
            st.markdown(f"""
            <div class="login-head">
                <div class="login-logo">📚</div>
                <div class="login-title">국어 관리 시스템</div>
                <div class="login-sub">학생 · 출결 · 성적 · 상담을 한곳에서</div>
                <div class="login-date">{t.strftime('%Y년 %m월 %d일')} ({WEEKDAYS[t.weekday()]})</div>
            </div>
            """, unsafe_allow_html=True)
            st.write("")
            # 양식(form)으로 감싸서, 비밀번호 입력 후 Enter 키만 눌러도 로그인
            with st.form("login_form", border=False):
                input_pw = st.text_input("비밀번호", type="password", placeholder="관리자 비밀번호",
                                         label_visibility="collapsed")
                login_ok = st.form_submit_button("로그인", width="stretch")
            if login_ok:
                if input_pw == ADMIN_PW:
                    st.session_state.logged_in = True
                    st.rerun()
                else:
                    st.error("비밀번호가 올바르지 않습니다.")
            st.markdown("<div class='login-foot'>🔒 관리자 전용 · 학생 개인정보 보호</div>", unsafe_allow_html=True)
    st.stop()

# ----------------- 본 프로그램 화면 -----------------

# [수정 1] 메뉴 이름을 상수로 두고, 아래 조건문에서도 같은 이름을 쓰도록 통일
MENU_TODAY = "🏠  오늘"
MENU_MEMBERS = "👥  구성원 등록/목록"
MENU_ATT = "📅  출결·수업 기록"
MENU_SCORE = "📝  성적 및 국어 평가"
MENU_LOG = "💬  상담/소통 일지"
MENU_PORTFOLIO = "👤  개인별 종합 조회"
MENU_TIMETABLE = "🗓️  내 시간표"
MENU_CLASS = "⚙️  반·시간표 관리"
MENU_CLASSVIEW = "🏫  반별 종합 조회"
MENU_BACKUP = "💾  데이터 백업"

# ----------------- 사이드바 꾸미기 -----------------
# 라디오 버튼의 동그라미를 숨기고, 메뉴 하나하나를 버튼처럼 보이게 함
st.markdown("""
<style>
/* 메뉴 항목 하나하나: 볼록 튀어나온 버튼
   (신버전 Streamlit: label[data-testid="stRadioOption"], 구버전: label[data-baseweb="radio"]) */
/* [수정 9] 메뉴 묶음이 사이드바 폭을 꽉 채우도록 */
section[data-testid="stSidebar"] [data-testid="stElementContainer"]:has([data-testid="stRadio"]),
section[data-testid="stSidebar"] [data-testid="stRadio"],
section[data-testid="stSidebar"] [data-testid="stRadio"] > div,
section[data-testid="stSidebar"] [role="radiogroup"],
section[data-testid="stSidebar"] [role="radiogroup"] > div { width: 100% !important; }
section[data-testid="stSidebar"] [role="radiogroup"] { align-items: stretch !important; }
section[data-testid="stSidebar"] label[data-testid="stRadioOption"],
section[data-testid="stSidebar"] label[data-baseweb="radio"] {
    display: flex;
    width: 100%;
    box-sizing: border-box;
    padding: 12px 16px;
    margin: 0 0 10px 0;
    border-radius: 12px;
    background: linear-gradient(180deg, #ffffff 0%, #eef0f4 100%);
    border: 1px solid #d5d9e0;
    box-shadow: 0 4px 0 #c3c8d1, 0 6px 10px rgba(0, 0, 0, 0.10);
    transition: transform 0.08s, box-shadow 0.08s;
    cursor: pointer;
}
/* 라디오 동그라미 숨기기 */
section[data-testid="stSidebar"] label[data-testid="stRadioOption"] > div > div:first-child:not([data-testid]),
section[data-testid="stSidebar"] label[data-baseweb="radio"] > div:first-child {
    display: none;
}
/* 마우스를 올렸을 때: 살짝 떠오름 */
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover,
section[data-testid="stSidebar"] label[data-baseweb="radio"]:hover {
    transform: translateY(-1px);
    box-shadow: 0 5px 0 #c3c8d1, 0 8px 14px rgba(0, 0, 0, 0.14);
}
/* 누르는 순간: 쑥 눌림 */
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:active,
section[data-testid="stSidebar"] label[data-baseweb="radio"]:active {
    transform: translateY(3px);
    box-shadow: 0 1px 0 #c3c8d1, 0 2px 4px rgba(0, 0, 0, 0.10);
}
/* 지금 선택된 메뉴: 눌린 채로 색이 들어간 버튼 */
section[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"],
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:has(input:checked),
section[data-testid="stSidebar"] label[data-baseweb="radio"]:has(input:checked) {
    background: linear-gradient(180deg, #ff6b6b 0%, #e63c3c 100%);
    border-color: #c92f2f;
    transform: translateY(3px);
    box-shadow: 0 1px 0 #a82424, inset 0 2px 4px rgba(0, 0, 0, 0.25);
}
section[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] p,
section[data-testid="stSidebar"] label[data-testid="stRadioOption"]:has(input:checked) p,
section[data-testid="stSidebar"] label[data-baseweb="radio"]:has(input:checked) p {
    color: #ffffff;
    font-weight: 700;
}
/* [수정 19] 한글이 단어 중간에서 줄바꿈되지 않도록 (예: '풀 / 어오기' 방지) */
[data-testid="stMarkdownContainer"] p,
[data-testid="stCaptionContainer"] { word-break: keep-all; overflow-wrap: anywhere; }
/* 메뉴 글자 크기 */
section[data-testid="stSidebar"] [role="radiogroup"] p {
    font-size: 1.02rem;
}

/* [수정 34] 탭(①②③, 시험 종류 등)도 사이드바 메뉴처럼 볼록한 버튼으로
   (신버전 Streamlit: [data-testid="stTab"], 구버전: [data-baseweb="tab-list"] button) */
[data-testid="stTabs"] [role="tablist"], [data-baseweb="tab-list"] {
    gap: 10px !important;
    padding: 6px 2px 12px 2px !important;
    flex-wrap: wrap;
    border-bottom: none !important;
    box-shadow: none !important;
}
[data-testid="stTabs"] [role="tab"], [data-baseweb="tab-list"] button[role="tab"] {
    height: auto !important;
    padding: 9px 20px !important;
    border-radius: 12px !important;
    background: linear-gradient(180deg, #ffffff 0%, #eef0f4 100%) !important;
    border: 1px solid #d5d9e0 !important;
    box-shadow: 0 4px 0 #c3c8d1, 0 6px 10px rgba(0, 0, 0, 0.08) !important;
    transition: transform 0.08s, box-shadow 0.08s;
    cursor: pointer;
}
[data-testid="stTabs"] [role="tab"] p, [data-baseweb="tab-list"] button[role="tab"] p {
    font-size: 1.05rem !important;
    font-weight: 600 !important;
    color: #31333f !important;
}
[data-testid="stTabs"] [role="tab"]:hover, [data-baseweb="tab-list"] button[role="tab"]:hover {
    transform: translateY(-1px);
    box-shadow: 0 5px 0 #c3c8d1, 0 8px 14px rgba(0, 0, 0, 0.12) !important;
}
/* 지금 열린 탭: 눌린 채로 빨갛게 */
[data-testid="stTabs"] [role="tab"][aria-selected="true"],
[data-baseweb="tab-list"] button[role="tab"][aria-selected="true"] {
    background: linear-gradient(180deg, #ff6b6b 0%, #e63c3c 100%) !important;
    border-color: #c92f2f !important;
    transform: translateY(3px);
    box-shadow: 0 1px 0 #a82424, inset 0 2px 4px rgba(0, 0, 0, 0.25) !important;
}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] p,
[data-baseweb="tab-list"] button[role="tab"][aria-selected="true"] p {
    color: #ffffff !important;
    font-weight: 700 !important;
}
/* 원래 있던 얇은 밑줄은 숨김 */
[data-baseweb="tab-highlight"], [data-baseweb="tab-border"] { display: none; }

/* [수정 35] 화면을 바꾸는 라디오(시험 종류, 이번 주/다음 주, 보강/휴강)도 탭처럼 볼록한 버튼으로
   (값을 입력하는 라디오는 일부러 그대로 둠) */
.st-key-exam_type_sel [role="radiogroup"], .st-key-tt_week [role="radiogroup"], .st-key-ev_kind [role="radiogroup"] {
    gap: 10px !important; flex-wrap: wrap; padding: 4px 2px 8px 2px;
}
.st-key-exam_type_sel label[data-testid="stRadioOption"], .st-key-exam_type_sel label[data-baseweb="radio"],
.st-key-tt_week label[data-testid="stRadioOption"], .st-key-tt_week label[data-baseweb="radio"],
.st-key-ev_kind label[data-testid="stRadioOption"], .st-key-ev_kind label[data-baseweb="radio"] {
    margin: 0 !important;
    padding: 9px 20px !important;
    border-radius: 12px;
    background: linear-gradient(180deg, #ffffff 0%, #eef0f4 100%);
    border: 1px solid #d5d9e0;
    box-shadow: 0 4px 0 #c3c8d1, 0 6px 10px rgba(0, 0, 0, 0.08);
    transition: transform 0.08s, box-shadow 0.08s;
    cursor: pointer;
}
/* 동그라미 숨기기 */
.st-key-exam_type_sel label[data-testid="stRadioOption"] > div > div:first-child:not([data-testid]), .st-key-tt_week label[data-testid="stRadioOption"] > div > div:first-child:not([data-testid]), .st-key-ev_kind label[data-testid="stRadioOption"] > div > div:first-child:not([data-testid]),
.st-key-exam_type_sel label[data-baseweb="radio"] > div:first-child, .st-key-tt_week label[data-baseweb="radio"] > div:first-child, .st-key-ev_kind label[data-baseweb="radio"] > div:first-child { display: none; }
.st-key-exam_type_sel label[data-testid="stRadioOption"] p, .st-key-exam_type_sel label[data-baseweb="radio"] p,
.st-key-tt_week label[data-testid="stRadioOption"] p, .st-key-tt_week label[data-baseweb="radio"] p,
.st-key-ev_kind label[data-testid="stRadioOption"] p, .st-key-ev_kind label[data-baseweb="radio"] p { font-size: 1.05rem !important; font-weight: 600; color: #31333f; }
.st-key-exam_type_sel label[data-testid="stRadioOption"]:hover, .st-key-exam_type_sel label[data-baseweb="radio"]:hover,
.st-key-tt_week label[data-testid="stRadioOption"]:hover, .st-key-tt_week label[data-baseweb="radio"]:hover,
.st-key-ev_kind label[data-testid="stRadioOption"]:hover, .st-key-ev_kind label[data-baseweb="radio"]:hover {
    transform: translateY(-1px);
    box-shadow: 0 5px 0 #c3c8d1, 0 8px 14px rgba(0, 0, 0, 0.12);
}
.st-key-exam_type_sel label[data-testid="stRadioOption"][data-selected="true"], .st-key-exam_type_sel label[data-testid="stRadioOption"]:has(input:checked), .st-key-exam_type_sel label[data-baseweb="radio"]:has(input:checked),
.st-key-tt_week label[data-testid="stRadioOption"][data-selected="true"], .st-key-tt_week label[data-testid="stRadioOption"]:has(input:checked), .st-key-tt_week label[data-baseweb="radio"]:has(input:checked),
.st-key-ev_kind label[data-testid="stRadioOption"][data-selected="true"], .st-key-ev_kind label[data-testid="stRadioOption"]:has(input:checked), .st-key-ev_kind label[data-baseweb="radio"]:has(input:checked) {
    background: linear-gradient(180deg, #ff6b6b 0%, #e63c3c 100%);
    border-color: #c92f2f;
    transform: translateY(3px);
    box-shadow: 0 1px 0 #a82424, inset 0 2px 4px rgba(0, 0, 0, 0.25);
}
.st-key-exam_type_sel label[data-testid="stRadioOption"][data-selected="true"] p, .st-key-exam_type_sel label[data-testid="stRadioOption"]:has(input:checked) p, .st-key-exam_type_sel label[data-baseweb="radio"]:has(input:checked) p,
.st-key-tt_week label[data-testid="stRadioOption"][data-selected="true"] p, .st-key-tt_week label[data-testid="stRadioOption"]:has(input:checked) p, .st-key-tt_week label[data-baseweb="radio"]:has(input:checked) p,
.st-key-ev_kind label[data-testid="stRadioOption"][data-selected="true"] p, .st-key-ev_kind label[data-testid="stRadioOption"]:has(input:checked) p, .st-key-ev_kind label[data-baseweb="radio"]:has(input:checked) p {
    color: #ffffff; font-weight: 700;
}
/* '시험 종류' 같은 제목 글씨도 조금 크고 굵게 */
.st-key-exam_type_sel [data-testid="stWidgetLabel"] p, .st-key-tt_week [data-testid="stWidgetLabel"] p, .st-key-ev_kind [data-testid="stWidgetLabel"] p { font-size: 1rem; font-weight: 700; }
[data-testid="stTabs"] [role="tab"]::after, [data-testid="stTabs"] [role="tab"]::before,
[data-testid="stTabs"] [role="tablist"]::after, [data-testid="stTabs"] [role="tablist"]::before { display: none !important; }
</style>
""", unsafe_allow_html=True)

with st.sidebar:
    # [수정 22] 사이드바 제목과 날짜 글씨 키우기
    _t = today_kst()
    st.markdown(f"""
    <div style="margin: 4px 0 6px 0;">
        <div style="font-size: 1.85rem; font-weight: 800; color: #262730; letter-spacing: -0.04em; line-height: 1.3; white-space: nowrap;">
            📚 국어 관리 시스템
        </div>
        <div style="font-size: 1.15rem; color: #5f6475; margin-top: 8px;">
            오늘 {_t.strftime('%Y년 %m월 %d일')} ({WEEKDAYS[_t.weekday()]})
        </div>
    </div>
    """, unsafe_allow_html=True)
    st.divider()
    menu = st.radio("메뉴 선택", [
        MENU_TODAY, MENU_TIMETABLE, MENU_ATT, MENU_SCORE, MENU_LOG, MENU_PORTFOLIO, MENU_CLASSVIEW,
        MENU_MEMBERS, MENU_CLASS, MENU_BACKUP
    ], label_visibility="collapsed", key="menu")
    st.divider()
    if st.button("🔒 로그아웃", width="stretch"):
        st.session_state.logged_in = False
        st.rerun()

# 저장 후 화면을 새로 그려도 완료 메시지가 보이도록 (오른쪽 아래 알림) [수정 16]
if "flash" in st.session_state:
    st.toast(st.session_state.pop("flash"))

# [수정 59] 바로 전 화면 기억: 출결 화면에 '새로' 들어온 것인지 알려고
st.session_state["_prev_menu"] = st.session_state.get("_cur_menu")
st.session_state["_cur_menu"] = st.session_state.get("menu")

# [수정 41] 다른 메뉴로 옮겨 가면 '학생 화면으로 돌아가기'는 잊음
if st.session_state.get("back_nav") and st.session_state["back_nav"][0] != st.session_state.get("menu"):
    st.session_state.pop("back_nav", None)


# 오늘 수업 카드의 '출결 입력' 버튼: 출결 메뉴로 이동하면서 그 반을 미리 선택 [수정 13]
def go_class_attendance(class_name, class_id=None):
    remember_class_back(MENU_ATT, class_id, class_name)
    st.session_state["menu"] = MENU_ATT
    st.session_state["bulk_class"] = class_name
    st.session_state["bulk_date"] = today_kst()
    st.session_state["_att_nav"] = True


# [수정 23] 어디서든 학생을 누르면 그 학생의 개인별 종합 조회로 이동
def go_class(class_id):
    """[수정 28] 반 페이지(반별 종합 조회)로 이동"""
    st.session_state.pop("back_nav", None)
    st.session_state["menu"] = MENU_CLASSVIEW
    st.session_state["cv_target_id"] = int(class_id)


def go_class_quiz(class_name, class_id=None):
    remember_class_back(MENU_SCORE, class_id, class_name)
    st.session_state["menu"] = MENU_SCORE
    st.session_state["exam_type_sel"] = "수업 테스트"
    st.session_state["qz_class"] = class_name


def go_class_event(class_name, class_id=None):
    remember_class_back(MENU_TIMETABLE, class_id, class_name)
    st.session_state["menu"] = MENU_TIMETABLE
    st.session_state["ev_cls"] = class_name
    st.session_state["ev_open"] = True


def go_log_for(label, member_id=None, name=None):
    """[수정 28] 학생이 미리 선택된 상담 입력 화면으로"""
    st.session_state["menu"] = MENU_LOG
    st.session_state["log_add_target"] = label
    if member_id is not None:   # [수정 41] 학생 화면에서 왔으면 돌아갈 길 기억
        st.session_state["back_nav"] = (MENU_LOG, "student", int(member_id), name)


def go_score_for(label, member_id=None, name=None):
    """[수정 28] 학생이 미리 선택된 성적 입력 화면으로"""
    st.session_state["menu"] = MENU_SCORE
    st.session_state.pop("sc_f_grp", None)     # [수정 58] 거르기를 풀어야 그 학생이 보임
    st.session_state.pop("sc_f_cls", None)
    for k in ["mk_stu", "ns_stu", "et_stu"]:
        st.session_state[k] = label
    if member_id is not None:
        st.session_state["back_nav"] = (MENU_SCORE, "student", int(member_id), name)


def back_link():
    """[수정 41·42] 학생·반 화면에서 넘어왔을 때만 맨 위에 작게 뜨는 '돌아가기'"""
    bk = st.session_state.get("back_nav")
    if bk and bk[0] == st.session_state.get("menu"):
        _menu, kind, tid, name = bk
        if kind == "student":
            st.button(f"← {name} 학생 화면으로 돌아가기", key="back_nav_btn", type="tertiary",
                      on_click=go_student, args=(tid,))
        else:
            st.button(f"← {name} 화면으로 돌아가기", key="back_nav_btn", type="tertiary",
                      on_click=go_class, args=(tid,))


def remember_class_back(target_menu, class_id, class_name):
    if class_id is not None:
        st.session_state["back_nav"] = (target_menu, "class", int(class_id), class_name)


def go_student(member_id):
    st.session_state.pop("back_nav", None)
    st.session_state["menu"] = MENU_PORTFOLIO
    st.session_state["pf_target_id"] = int(member_id)


def student_button(member_id, name, key):
    st.button(f"👤 {name} 학생 종합 조회 →", key=key, on_click=go_student, args=(member_id,), type="primary")


TASK_KINDS = ["개별 보강", "재시험", "과제 재제출", "기타"]
TASK_ICONS = {"개별 보강": "🙋", "재시험": "📝", "과제 재제출": "📚", "기타": "📌"}
MK_METHODS = ["대면", "동영상", "자료 제공", "보강 안 함"]        # [수정 57] 개별 보강 방식 / [수정 64] 보강 안 함
MK_ICONS = {"대면": "🙋", "동영상": "🎬", "자료 제공": "📄", "보강 안 함": "⏭️"}
MK_SKIP = "보강 안 함"   # 결석은 그대로 두고 사유만 남김 (저장하면 바로 완료 처리)


def task_title(kind, method):
    """'🎬 개별 보강 · 동영상'처럼 종류와 방식을 한 번에"""
    m_ = sv(method)
    if kind == "개별 보강" and m_ == MK_SKIP:
        return "⏭️ 보강 안 함"
    if kind == "개별 보강" and m_:
        return f"{MK_ICONS.get(m_, '🙋')} 개별 보강 · {m_}"
    return f"{TASK_ICONS.get(kind, '📌')} {kind}"


def load_tasks(where_sql="", params=None):
    """[수정 56] 학생 할 일 불러오기"""
    with engine.connect() as conn:
        return rq(text(f"""
            SELECT t.id, t.member_id, m.name, m.group_name, t.kind, COALESCE(t.method, '') AS method,
                   t.due_date, t.start_time, t.memo,
                   t.class_id, COALESCE(c.name, '') AS class_name, t.origin_date, t.done, t.done_date
            FROM student_tasks t JOIN members m ON m.id = t.member_id
            LEFT JOIN classes c ON c.id = t.class_id
            {where_sql}
            ORDER BY t.due_date, t.start_time NULLS LAST, t.id
        """), conn, params=params or {})


def josa(word, with_batchim, without_batchim):
    """한글 조사 고르기: josa('보강', '을', '를') → '보강을' / 로·으로는 ㄹ받침도 '로'"""
    last = next((ch for ch in reversed(str(word)) if "가" <= ch <= "힣"), None)
    if last is None:
        return f"{word}{without_batchim}"
    jong = (ord(last) - 0xAC00) % 28
    if with_batchim == "으로":
        return f"{word}{'로' if jong in (0, 8) else '으로'}"
    return f"{word}{with_batchim if jong else without_batchim}"


def _d_label(d_str):
    d_ = datetime.strptime(d_str, "%Y-%m-%d").date()
    return f"{d_.month}/{d_.day}({WEEKDAYS[d_.weekday()]})"


def task_done(task_id):
    """완료 표시 — 개별 보강이면 결석했던 날 출결을 '보강완료'로"""
    msg = "✅ 완료로 표시했어요."
    with engine.begin() as conn:
        row = conn.execute(text("SELECT kind, member_id, class_id, origin_date FROM student_tasks WHERE id = :i"),
                           {"i": int(task_id)}).fetchone()
        conn.execute(text("UPDATE student_tasks SET done = TRUE, done_date = :d WHERE id = :i"),
                     {"d": str(today_kst()), "i": int(task_id)})
        if row and row.kind == "개별 보강" and row.origin_date:
            sql = "UPDATE attendance SET status = '보강완료' WHERE member_id = :m AND event_date = :o AND status = '결석'"
            prm = {"m": row.member_id, "o": row.origin_date}
            if row.class_id is not None:
                sql += " AND class_id = :c"
                prm["c"] = row.class_id
            if conn.execute(text(sql), prm).rowcount:
                msg += f" {_d_label(row.origin_date)} 결석이 '보강완료'로 바뀌었어요."
    st.session_state["flash"] = msg


def task_undo(task_id):
    """완료 되돌리기 — 개별 보강이면 '보강완료'를 다시 '결석'으로"""
    with engine.begin() as conn:
        row = conn.execute(text("SELECT kind, member_id, class_id, origin_date FROM student_tasks WHERE id = :i"),
                           {"i": int(task_id)}).fetchone()
        conn.execute(text("UPDATE student_tasks SET done = FALSE, done_date = NULL WHERE id = :i"), {"i": int(task_id)})
        if row and row.kind == "개별 보강" and row.origin_date:
            sql = "UPDATE attendance SET status = '결석' WHERE member_id = :m AND event_date = :o AND status = '보강완료'"
            prm = {"m": row.member_id, "o": row.origin_date}
            if row.class_id is not None:
                sql += " AND class_id = :c"
                prm["c"] = row.class_id
            conn.execute(text(sql), prm)
    st.session_state["flash"] = "↩️ 완료를 되돌렸어요."


def task_move(task_id, date_key):
    """날짜 미루기"""
    nd = st.session_state.get(date_key)
    if not nd:
        return
    with engine.begin() as conn:
        conn.execute(text("UPDATE student_tasks SET due_date = :d WHERE id = :i"), {"d": str(nd), "i": int(task_id)})
    st.session_state["flash"] = f"📅 날짜를 {josa(f'{nd.month}/{nd.day}({WEEKDAYS[nd.weekday()]})', '으로', '로')} 옮겼어요."


def task_delete(task_id):
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM student_tasks WHERE id = :i"), {"i": int(task_id)})
    st.session_state["flash"] = "🗑️ 할 일을 취소했어요."


def task_cards(df, kp, show_student=True):
    """[수정 56] 할 일 카드: 완료 · 미루기 · 취소 (· 학생 화면으로)"""
    t_ = today_kst()
    for r in df.itertuples():
        d_ = datetime.strptime(r.due_date, "%Y-%m-%d").date()
        gap = (t_ - d_).days
        when = ("오늘" if gap == 0 else (f"<span style='color:#d33'>⚠️ {gap}일 지남</span>" if gap > 0 else "")) \
            + f" {d_.month}/{d_.day}({WEEKDAYS[d_.weekday()]})" + (f" {sv(r.start_time)}" if sv(r.start_time) else "")
        with st.container(border=True):
            who = f"{r.name} ({sv(r.group_name, '소속 없음')}) · " if show_student else ""
            ic_, _, tx_ = task_title(r.kind, r.method).partition(" ")
            st.markdown(f"{ic_} **{who}{tx_}** · {when}", unsafe_allow_html=True)
            sub = []
            if sv(r.origin_date):
                sub.append(f"{_d_label(r.origin_date)} {sv(r.class_name)} 결석분".replace("  ", " "))
            elif sv(r.class_name):
                sub.append(sv(r.class_name))
            if sv(r.memo):
                sub.append(sv(r.memo))
            if sub:
                st.caption(md(" · ".join(sub)))
            cs = st.columns([1, 1, 1, 1.2] if show_student else [1, 1, 1])
            cs[0].button("✅ 완료", key=f"{kp}_tdone_{r.id}", on_click=task_done, args=(r.id,), type="primary",
                         width="stretch")
            with cs[1].popover("📅 미루기", width="stretch"):
                st.date_input("새 날짜", value=max(d_, t_) + timedelta(days=1), key=f"{kp}_tmv_{r.id}")
                st.button("이 날로 옮기기", key=f"{kp}_tmvb_{r.id}", on_click=task_move, args=(r.id, f"{kp}_tmv_{r.id}"))
            with cs[2].popover("🗑️ 취소", width="stretch"):
                st.caption("이 할 일을 지울까요?")
                st.button("네, 지워요", key=f"{kp}_tdel_{r.id}", on_click=task_delete, args=(r.id,))
            if show_student:
                cs[3].button("👤 학생 →", key=f"{kp}_tstu_{r.id}", on_click=go_student, args=(int(r.member_id),),
                             width="stretch")


def load_followups(until_date):
    """[수정 30] 아직 안 한 '다시 연락' 약속 (until_date까지, None이면 전부)"""
    with engine.connect() as conn:
        df = rq(text("""
            SELECT l.id, l.member_id, l.log_date, l.topic, l.target, l.followup_date, l.followup_note,
                   m.name, m.contact, m.parent_contact, m.parent_relation
            FROM logs l JOIN members m ON m.id = l.member_id
            WHERE l.followup_date IS NOT NULL AND l.followup_date <> ''
              AND NOT COALESCE(l.followup_done, FALSE)
              AND l.followup_date <= :u
            ORDER BY l.followup_date, m.name
        """), conn, params={"u": str(until_date) if until_date else "9999-12-31"})
    return df


def mark_followup_done(log_id, name):
    with engine.begin() as conn:
        conn.execute(text("UPDATE logs SET followup_done = TRUE WHERE id = :id"), {"id": int(log_id)})
    st.session_state["flash"] = f"✅ {name} 연락 완료로 표시했어요."


def followup_cards(df, keyp):
    """[수정 30] '연락할 일' 카드: 날짜·학생·할 일·전화번호 + [완료] [학생 보기]"""
    today = today_kst()
    for f in df.itertuples():
        fd = datetime.strptime(f.followup_date, "%Y-%m-%d").date()
        gap = (today - fd).days
        when = (":blue[**오늘**]" if gap == 0 else f":red[**⏰ {gap}일 지남**]" if gap > 0 else f":gray[{-gap}일 뒤]")
        who = sv(f.target, "미분류")
        rel = sv(f.parent_relation)
        phone = (f"👪 학부모{(' (' + rel + ')') if rel else ''} {sv(f.parent_contact, '번호 없음')}"
                 if who in ("학부모", "둘 다") else f"📞 학생 {sv(f.contact, '번호 없음')}")
        with st.container(border=True):
            # 좁은 칸(오늘 화면)에서도 버튼이 잘리지 않게: 내용 위, 버튼 아래
            st.markdown(md(f"**{fd.month}/{fd.day}({WEEKDAYS[fd.weekday()]}) · {f.name}** ({who})　{when}"))
            st.caption(md(f"{sv(f.followup_note) or sv(f.topic)}  \n{phone}"))
            b, c, _ = st.columns([1, 1.2, 1.3])
            b.button("✅ 완료", key=f"{keyp}_fu_done_{f.id}", on_click=mark_followup_done,
                     args=(f.id, f.name), width="stretch")
            c.button("👤 학생 보기", key=f"{keyp}_fu_stu_{f.id}", on_click=go_student,
                     args=(f.member_id,), width="stretch")


def student_table(df_show, member_ids, names, key, hint="👆 맨 왼쪽 네모 칸을 누르면 그 학생의 종합 조회로 갈 수 있어요."):
    """[수정 26] 학생이 들어 있는 표: 줄을 고르면 '학생 종합 조회 →' 버튼이 나옴"""
    st.caption(hint)
    ev = st.dataframe(df_show, hide_index=True, width="stretch",
                      on_select="rerun", selection_mode="single-row", key=key)
    if ev.selection.rows:
        i = ev.selection.rows[0]
        if i < len(member_ids):
            student_button(int(member_ids[i]), names[i], f"{key}_go")
    return ev


def pick_member(m_df, key, label):
    """[수정 53] 학교·학년 / 수강반으로 좁혀서 학생 고르기 (m_df: id, name, group_name, status)
    - 이름이 같은 학생이 있을 때만 번호를 붙여 구분"""
    with engine.connect() as conn:
        cm = rq("""
            SELECT cm.member_id, c.name FROM class_members cm JOIN classes c ON c.id = cm.class_id
            WHERE c.active ORDER BY c.name
        """, conn)
    groups = sorted({sv(g) for g in m_df["group_name"] if sv(g)})
    cls_names = sorted(set(cm["name"]))
    f1, f2 = st.columns(2)   # 좁은 칸에서도 안 잘리게: 거르는 칸 2개 위, 학생 칸은 아래 한 줄로
    g_sel = f1.selectbox("학교·학년", ["전체"] + groups, key=f"{key}_grp")
    c_sel = f2.selectbox("수강반", ["전체"] + cls_names, key=f"{key}_cls")
    view = m_df
    if g_sel != "전체":
        view = view[view["group_name"].fillna("") == g_sel]
    if c_sel != "전체":
        view = view[view["id"].isin(set(cm[cm["name"] == c_sel]["member_id"]))]
    view = view.sort_values("name")
    if view.empty:
        st.selectbox(label, ["조건에 맞는 학생이 없어요"], key=f"{key}_none", disabled=True)
        return None
    dup = set(m_df["name"][m_df["name"].duplicated()])
    lab = {int(r["id"]): (f"{r['name']} ({sv(r['group_name'], '소속 없음')})"
                          + (f" · #{int(r['id'])}" if r["name"] in dup else "")
                          + (" · 퇴원" if sv(r.get("status")) == "퇴원" else "")) for _, r in view.iterrows()}
    return st.selectbox(f"{label} ({len(lab)}명)", list(lab.keys()), format_func=lambda i: lab[i], key=f"{key}_sel")


def hw_summary(df, col="과제"):
    """과제 검사 결과를 '완료 3 · 미흡 1 · 안 함 1' 형태로"""
    if df is None or df.empty or col not in df:
        return ""
    vals = df[col].fillna("").tolist()
    parts = [f"{o} {vals.count(o)}" for o in HW_OPTIONS[1:] if vals.count(o)]
    return " · ".join(parts)


# 0. 오늘 (첫 화면) [수정 10, 13]
if menu == MENU_TODAY:
    t = today_kst()
    t_str = str(t)
    week_ago = str(t - timedelta(days=7))
    st.header(f"🏠 오늘 · {t.strftime('%m월 %d일')} ({WEEKDAYS[t.weekday()]})")

    with engine.connect() as conn:
        active = rq(f"SELECT id, name, group_name FROM members {ACTIVE_ONLY} ORDER BY group_name, name", conn)
        class_roster = rq(f"""
            SELECT cm.class_id, cm.member_id
            FROM class_members cm JOIN members m ON m.id = cm.member_id
            {ACTIVE_ONLY.replace('status', 'm.status')}
        """, conn)
        att_today = rq(text("""
            SELECT a.member_id, a.class_id, m.name AS 이름, m.group_name AS 소속,
                   COALESCE(c.name, '') AS 반, a.status AS 상태, COALESCE(a.homework_status, '') AS 과제
            FROM attendance a JOIN members m ON a.member_id = m.id
            LEFT JOIN classes c ON c.id = a.class_id
            WHERE a.event_date = :d ORDER BY c.name, m.name
        """), conn, params={"d": t_str})
        log_week = conn.execute(text("SELECT COUNT(*) FROM logs WHERE log_date >= :d"), {"d": week_ago}).scalar()
        recent_logs = rq("""
            SELECT l.log_date AS 일자, m.name AS 이름, m.group_name AS 소속,
                   COALESCE(NULLIF(l.target, ''), '미분류') AS 대상, l.topic AS 주제,
                   l.details, l.member_id
            FROM logs l JOIN members m ON l.member_id = m.id
            ORDER BY l.log_date DESC, l.id DESC LIMIT 5
        """, conn)
        recent_scores = rq("""
            SELECT s.record_date AS 일자, COALESCE(s.exam_type, '모의고사') AS 종류, m.name AS 이름,
                   s.category AS 시험, s.score, s.max_score, s.member_id, m.group_name,
                   s.grade, s.exam_scope, s.quiz_format, s.wrong_questions, s.feedback,
                   s.reading_score, s.literature_score, s.grammar_score, s.school_avg
            FROM scores s JOIN members m ON s.member_id = m.id
            ORDER BY s.record_date DESC, s.id DESC LIMIT 5
        """, conn)
        if not recent_scores.empty:
            recent_scores["점수"] = [fmt_score(a, b) for a, b in zip(recent_scores["score"], recent_scores["max_score"])]

    # [수정 27] 오늘 실제 수업 = 정규 + 보강 - 휴강
    sess_today = load_sessions(t, t)
    is_cx = sess_today["canceled"].astype(bool)
    canceled_today = sess_today[is_cx]
    today_classes = sess_today[~is_cx].rename(columns={"class_id": "id"}).reset_index(drop=True)
    upcoming = load_sessions(t + timedelta(days=1), t + timedelta(days=7))
    upcoming = upcoming[(upcoming["kind"] == "보강") | (upcoming["canceled"])] if not upcoming.empty else upcoming

    # 오늘 출석해야 하는 학생: 오늘 수업이 있으면 그 반 학생들, 없으면 재원생 전체
    if not today_classes.empty:
        expected_ids = set(class_roster[class_roster["class_id"].isin(today_classes["id"])]["member_id"])
    else:
        expected_ids = set(active["id"])
    entered_ids = set(att_today["member_id"]) if not att_today.empty else set()
    absent_late = att_today[att_today["상태"].isin(["결석", "지각"])] if not att_today.empty else att_today

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("오늘 수업", f"{today_classes['id'].nunique()}개")
    c2.metric("오늘 출결 입력", f"{len(entered_ids & expected_ids)} / {len(expected_ids)}명")
    c3.metric("오늘 결석·지각", f"{len(absent_late)}명")
    c4.metric("최근 7일 상담", f"{log_week}건")

    st.divider()
    col_l, col_r = st.columns(2)

    with col_l:
        st.subheader("📚 오늘 수업")
        # [수정 40] 놓친 기록: 있을 때만 작게 나타남
        missed = find_missed_records(t)
        if not missed.empty:
            n_items = sum(len(x) for x in missed["issues"])
            with st.expander(f"📋 놓친 기록 {len(missed)}일 · {n_items}건 (최근 2주) — 눌러서 확인", expanded=False):
                st.caption("수업이 있었던 날 중 빠진 기록이에요. '기록하기'를 누르면 그 날짜로 바로 열려요.")
                for mm in missed.itertuples():
                    md_ = datetime.strptime(mm.date, "%Y-%m-%d").date()
                    with st.container(border=True):
                        st.markdown(md(f"**{md_.month}/{md_.day}({WEEKDAYS[md_.weekday()]}) {mm.start_time}　{mm.name}**"
                                       + ("　`🔁 보강`" if mm.kind == "보강" else ("　`🔁 보강 포함`" if mm.kind == "보강+정규" else ""))))
                        st.caption("빠진 것: " + " · ".join(mm.issues)
                                   + (md(f"　|　검사할 과제: {mm.hw}") if "📝 과제 검사" in mm.issues and mm.hw else ""))
                        hw_only = "📝 과제 검사" in mm.issues
                        k1, k2, k3 = st.columns([1, 1, 1.1])
                        k1.button("기록하기 →", key=f"miss_go_{mm.class_id}_{mm.date}", type="primary",
                                  on_click=go_record_date, args=(mm.name, mm.date), width="stretch")
                        k2.button("🚫 수업 없었음", key=f"miss_no_{mm.class_id}_{mm.date}",
                                  on_click=mark_no_class,
                                  args=(mm.class_id, mm.date, mm.kind, mm.event_id, mm.name), width="stretch",
                                  help="정규 수업이면 그날을 휴강으로, 보강이면 그 보강 일정을 지워요.")
                        if hw_only:   # [수정 62] 과제 검사가 빠진 카드에만
                            k3.button("📝 검사 생략", key=f"miss_skip_{mm.class_id}_{mm.date}",
                                      on_click=skip_hw_check, args=(mm.class_id, mm.date, mm.name), width="stretch",
                                      help="그날 과제 검사를 하지 않았을 때. '검사 생략'으로 남고 과제 완료율에는 들어가지 않아요.")

        # [수정 27] 다가오는 일주일 보강·휴강 미리 알림
        if not upcoming.empty:
            lines = []
            for u in upcoming.itertuples():
                ud = datetime.strptime(u.date, "%Y-%m-%d").date()
                tag = "🔁 보강" if u.kind == "보강" else "🚫 휴강"
                lines.append(f"{tag} · {ud.month}/{ud.day}({WEEKDAYS[ud.weekday()]}) {u.start_time} {u.name}"
                             + (f" — {u.memo}" if u.memo else ""))
            st.info(md("**📌 다가오는 보강·휴강**  \n" + "  \n".join(lines)))
        if not canceled_today.empty:
            st.caption(md("🚫 오늘 휴강: " + ", ".join(
                f"{c.start_time} {c.name}" + (f" ({c.memo})" if c.memo else "") for c in canceled_today.itertuples())))
        if today_classes.empty:
            st.info("오늘은 수업이 없습니다. '반·시간표 관리'에서 정규 시간을, '내 시간표'에서 보강을 잡을 수 있어요.")
        else:
            # [수정 19] 반별 수업 기록: 오늘 기록 여부 + 지난 시간 과제
            with engine.connect() as conn:
                lesson_hist = rq(text("""
                    SELECT class_id, lesson_date, content, homework, due_date, notes FROM lessons
                    WHERE lesson_date <= :d ORDER BY lesson_date DESC
                """), conn, params={"d": t_str})
            for r in today_classes.itertuples():
                roster_ids = set(class_roster[class_roster["class_id"] == r.id]["member_id"])
                my_ls = lesson_hist[lesson_hist["class_id"] == r.id]
                logged_today = (my_ls["lesson_date"] == t_str).any()
                prev_hw = my_ls[(my_ls["lesson_date"] < t_str) & my_ls["homework"].map(is_real_hw).astype(bool)]
                done = len(set(att_today[att_today["class_id"] == r.id]["member_id"])) if not att_today.empty else 0
                with st.container(border=True):
                    a, b = st.columns([3, 1.3])
                    a.markdown(md(f"**{r.start_time}~{r.end_time}**　{r.name}"
                                  + ("　`🔁 보강`" if r.kind == "보강" else "")))
                    if r.kind == "보강" and r.memo:
                        a.caption(md(f"보강 메모: {r.memo}"))
                    if done == 0:
                        a.caption(f"학생 {len(roster_ids)}명 · 출결 미입력")
                    elif done >= len(roster_ids):
                        a.caption(f"학생 {len(roster_ids)}명 · ✅ 출결 완료")
                    else:
                        a.caption(f"학생 {len(roster_ids)}명 · 출결 {done}/{len(roster_ids)}명 입력")
                    if not prev_hw.empty:
                        h = prev_hw.iloc[0]
                        a.markdown(md(f"📝 **지난 과제** ({h['lesson_date'][5:].replace('-', '/')} 수업): {h['homework']}"))
                        # [수정 25] 과제 검사 결과
                        my_att_hw = att_today[att_today["class_id"] == r.id] if not att_today.empty else att_today
                        hs = hw_summary(my_att_hw)
                        a.caption(f"과제 검사: {hs}" if hs else "과제 검사: 아직 안 함")
                    b.button("출결·수업 기록 →", key=f"go_att_{r.id}_{r.start_time}",
                             on_click=go_class_attendance, args=(r.name,), width="stretch")
                    b.button("🏫 반 보기", key=f"go_cls_{r.id}_{r.start_time}",
                             on_click=go_class, args=(r.id,), width="stretch")
                    # [수정 23] 오늘 수업 기록을 그 자리에서 펼쳐 보기
                    if logged_today:
                        lt = my_ls[my_ls["lesson_date"] == t_str].iloc[0]
                        with a.popover("📖 오늘 수업 기록 ✅ 보기"):
                            st.markdown(f"**{r.name}** · {t.strftime('%m/%d')} {r.start_time}~{r.end_time}")
                            st.markdown("**수업 내용**")
                            st.write(md(sv(lt["content"], "-")))
                            st.markdown("**과제**")
                            hw_txt = sv(lt["homework"], "-")
                            if sv(lt["homework"]) and sv(lt["due_date"]):
                                hw_txt += f"  \n(제출: {lt['due_date'][5:].replace('-', '/')})"
                            st.write(md(hw_txt))
                            if sv(lt["notes"]):
                                st.caption(md(f"메모: {sv(lt['notes'])}"))
                            my_att = att_today[att_today["class_id"] == r.id] if not att_today.empty else att_today
                            if not my_att.empty:
                                st.markdown("**오늘 출결**")
                                for stt in STATUS_OPTIONS:
                                    who = my_att[my_att["상태"] == stt]["이름"].tolist()
                                    if who:
                                        st.write(f"{stt} {len(who)}명: " + ", ".join(who))
                                if hw_summary(my_att):
                                    st.markdown("**과제 검사**")
                                    for o in HW_OPTIONS[1:]:
                                        who = my_att[my_att["과제"] == o]["이름"].tolist()
                                        if who:
                                            st.write(f"{o} {len(who)}명: " + ", ".join(who))
                    else:
                        a.caption("📖 오늘 수업 기록 아직 없음")

        st.subheader("📅 오늘 출결")
        if att_today.empty:
            st.info("오늘 입력된 출결이 아직 없습니다.")
        else:
            st.caption("👆 맨 왼쪽 네모 칸을 누르면 그 학생의 종합 조회로 갈 수 있어요.")
            ev_att = st.dataframe(att_today.drop(columns=["member_id", "class_id"]), hide_index=True, width="stretch",
                                  on_select="rerun", selection_mode="single-row", key="today_att_tbl")
            if ev_att.selection.rows:
                ra = att_today.iloc[ev_att.selection.rows[0]]
                student_button(ra["member_id"], ra["이름"], "go_stu_att")

    with col_r:
        # [수정 56] 오늘(과 밀린) 학생 할 일
        tasks_due = load_tasks("WHERE NOT t.done AND t.due_date <= :d", {"d": t_str})
        n_task_soon = len(load_tasks("WHERE NOT t.done AND t.due_date > :d AND t.due_date <= :w",
                                     {"d": t_str, "w": str(t + timedelta(days=7))}))
        if not tasks_due.empty:
            n_late = int((tasks_due["due_date"] < t_str).sum())
            st.subheader(f"📌 오늘 학생 할 일 {len(tasks_due)}건" + (f" (밀린 것 {n_late})" if n_late else ""))
            task_cards(tasks_due, "today")
        if n_task_soon:
            st.caption(f"📌 앞으로 일주일 안에 학생 할 일 {n_task_soon}건이 있어요. (학생 화면에서 볼 수 있어요)")

        # [수정 30] 오늘(과 지난) 연락할 일
        due = load_followups(t)
        soon = load_followups(t + timedelta(days=7))
        n_soon = len(soon) - len(due)
        if not due.empty:
            st.subheader(f"📞 오늘 연락할 일 {len(due)}건")
            followup_cards(due, "today")
            if n_soon > 0:
                st.caption(f"앞으로 일주일 안에 연락할 일 {n_soon}건 더 있어요. ('상담/소통 일지'에서 전부 볼 수 있어요)")
        elif n_soon > 0:
            st.caption(f"📞 앞으로 일주일 안에 연락할 일 {n_soon}건이 있어요.")
        st.subheader("💬 최근 상담")
        if recent_logs.empty:
            st.info("상담 기록이 없습니다.")
        else:
            st.caption("👆 맨 왼쪽 네모 칸을 누르면 상담 내용 전체가 보여요.")
            ev_lg = st.dataframe(recent_logs[["일자", "이름", "대상", "주제"]], hide_index=True, width="stretch",
                                 on_select="rerun", selection_mode="single-row", key="today_log_tbl")
            if ev_lg.selection.rows:
                rl = recent_logs.iloc[ev_lg.selection.rows[0]]
                with st.container(border=True):
                    st.markdown(f"**{rl['일자']} · {rl['이름']}** ({sv(rl['소속'], '소속 없음')}) · {rl['대상']}")
                    st.markdown(f"**주제:** {rl['주제']}")
                    st.write(md(sv(rl["details"], "(상세 내용 없음)")))
                    student_button(rl["member_id"], rl["이름"], "go_stu_log")

        st.subheader("📝 최근 시험 결과")
        if recent_scores.empty:
            st.info("성적 기록이 없습니다.")
        else:
            st.caption("👆 맨 왼쪽 네모 칸을 누르면 범위·틀린 문항·피드백이 보여요.")
            ev_sc = st.dataframe(recent_scores[["일자", "종류", "이름", "시험", "점수"]], hide_index=True, width="stretch",
                                 on_select="rerun", selection_mode="single-row", key="today_score_tbl")
            if ev_sc.selection.rows:
                rs = recent_scores.iloc[ev_sc.selection.rows[0]]

                def _v(x):
                    return "" if x is None or (isinstance(x, float) and pd.isna(x)) else str(x)

                with st.container(border=True):
                    st.markdown(f"**{EXAM_ICONS.get(rs['종류'], '')} {rs['시험']}** · {rs['일자']}")
                    st.markdown(f"**{rs['이름']}** ({_v(rs['group_name']) or '소속 없음'}) · 점수 **{rs['점수']}**"
                                + (f" · {rs['grade']}" if _v(rs['grade']) else ""))
                    if rs["종류"] == "수업 테스트" and rs["max_score"]:
                        st.caption(f"정답률 {float(rs['score']) / float(rs['max_score']) * 100:.0f}%"
                                   + (f" · 유형 {rs['quiz_format']}" if _v(rs['quiz_format']) else ""))
                    if rs["종류"] == "모의고사" and _v(rs["reading_score"]):
                        st.caption(f"독서와 작문 {float(rs['reading_score']):g} · 문학 {float(rs['literature_score'] or 0):g} · "
                                   f"화법과 언어 {float(rs['grammar_score'] or 0):g}")
                    if _v(rs["school_avg"]):
                        st.caption(f"학교 평균 {float(rs['school_avg']):g}")
                    if _v(rs["exam_scope"]):
                        st.write(md(f"**범위:** {rs['exam_scope']}"))
                    if _v(rs["wrong_questions"]):
                        st.write(md(f"**틀린 문항:** {rs['wrong_questions']}"))
                    if _v(rs["feedback"]):
                        st.write(md(f"**피드백:** {rs['feedback']}"))
                    student_button(rs["member_id"], rs["이름"], "go_stu_score")

# 1. 구성원 등록 및 목록
elif menu == MENU_MEMBERS:
    st.header("👥 구성원 등록 및 목록")
    col_add, col_edit, col_del = st.columns([1, 1, 1])
    # [수정 33] 학생 등록·수정에서도 수강 반을 고를 수 있게
    with engine.connect() as conn:
        all_cls = rq("SELECT id, name, active FROM classes ORDER BY active DESC, name", conn)
    cls_name_of = {int(r["id"]): r["name"] + ("" if r["active"] else " (운영 종료)") for _, r in all_cls.iterrows()}
    cls_active = all_cls["active"].astype(bool)   # [수정 39] 반이 하나도 없을 때도 안전하게
    act_names = list(all_cls[cls_active]["name"])
    all_names = list(all_cls["name"])
    inactive_names = set(all_cls[~cls_active]["name"])

    def cls_label(n):
        return n + (" (운영 종료)" if n in inactive_names else "")

    def _norm(n):
        return "".join(str(n).split()).lower()

    def resolve_classes(conn, names):
        """[수정 36] 고른 반 이름 → 반 번호. 목록에 없는 새 이름이면 그 자리에서 반을 새로 만듦"""
        existing = rq(text("SELECT id, name FROM classes"), conn)
        by_norm = {_norm(n): int(i) for i, n in zip(existing["id"], existing["name"])}
        ids, created = [], []
        for n in names:
            n = str(n).strip()
            if not n:
                continue
            if _norm(n) in by_norm:
                ids.append(by_norm[_norm(n)])
            else:
                new_cid = conn.execute(text(
                    "INSERT INTO classes (name, grade, notes, active) VALUES (:n, '', '', TRUE) RETURNING id"
                ), {"n": n}).scalar()
                by_norm[_norm(n)] = int(new_cid)
                ids.append(int(new_cid))
                created.append(n)
        return ids, created

    def created_note(created):
        if not created:
            return ""
        return (" · 새 반 " + ", ".join(f"'{c}'" for c in created) + "도 만들었어요."
                " 수업 시간은 '반·시간표 관리 → ② 수업 시간'에서 넣어 주세요.")

    def set_member_classes(conn, member_id, class_ids):
        conn.execute(text("DELETE FROM class_members WHERE member_id = :m"), {"m": int(member_id)})
        for cid_ in class_ids:
            conn.execute(text("INSERT INTO class_members (class_id, member_id) VALUES (:c, :m) ON CONFLICT DO NOTHING"),
                         {"c": int(cid_), "m": int(member_id)})

    # [수정 18] 등록 버튼을 누르면 실행: 같은 이름이 있으면 먼저 확인, 저장 후 입력칸 비우기
    def add_member_cb():
        nm = st.session_state.get("new_name", "").strip()
        if not nm:
            st.session_state["add_msg"] = ("warning", "학생 이름을 입력해 주세요.")
            return
        with engine.connect() as conn:
            dup = rq(text("SELECT id, name, group_name, status FROM members WHERE name = :n ORDER BY id"),
                                    conn, params={"n": nm})
        if not dup.empty and not st.session_state.get("new_dup_ok", False):
            who = ", ".join(f"{r['name']}({sv(r['group_name'], '소속 없음')}, {sv(r['status'], '재원')}) · ID {r['id']}"
                            for _, r in dup.iterrows())
            st.session_state["add_msg"] = ("warning",
                f"이미 같은 이름이 등록되어 있어요 → {who}\n\n"
                "동명이인이 맞다면 위의 '동명이인이 맞습니다'를 체크하고 다시 등록하세요.")
            return
        with engine.begin() as conn:
            new_id = conn.execute(text("""
                INSERT INTO members (name, group_name, contact, notes, status, parent_contact, parent_relation)
                VALUES (:name, :group_name, :contact, :notes, '재원', :pc, :pr)
                RETURNING id
            """), {"name": nm, "group_name": st.session_state.get("new_group", "").strip(),
                   "contact": st.session_state.get("new_contact", "").strip(),
                   "notes": st.session_state.get("new_notes", "").strip(),
                   "pc": st.session_state.get("new_parent", "").strip(),
                   "pr": "" if st.session_state.get("new_parent_rel", "-") == "-" else st.session_state.get("new_parent_rel")}).scalar()
            picked_cls = st.session_state.get("new_classes", [])
            created = []
            if picked_cls:
                ids_, created = resolve_classes(conn, picked_cls)
                set_member_classes(conn, new_id, ids_)
        for k in ["new_name", "new_group", "new_contact", "new_notes", "new_parent"]:
            st.session_state[k] = ""
        st.session_state["new_parent_rel"] = "-"
        st.session_state["new_classes"] = []
        st.session_state["new_dup_ok"] = False
        cls_txt = ", ".join(str(c) for c in picked_cls)
        st.session_state["flash"] = (f"✅ '{nm}' 학생을 등록했어요." + (f" (수강 반: {cls_txt})" if cls_txt else "")
                                     + created_note(created))

    with col_add:
        with st.expander("➕ 새 학생 등록", expanded=False):
            with st.form("add_member_form"):
                st.text_input("학생 이름 *", key="new_name")
                st.text_input("소속 학교·학년", placeholder="평택고1, 한광중3", key="new_group",
                              help="다니는 학교와 학년이에요. 학원 반은 아래 '수강 반'에서 골라요.")
                st.multiselect("수강 반 (선택, 여러 개 가능)", act_names, key="new_classes",
                               accept_new_options=True, select_all=False,
                               placeholder="반을 고르거나, 새 반 이름을 입력하고 Enter",
                               help="목록에 없는 반은 이름을 입력하고 Enter를 누르면, 등록할 때 새 반이 함께 만들어져요.")
                st.text_input("학생 연락처", placeholder="010-0000-0000", key="new_contact")
                p1, p2 = st.columns([2, 1])
                p1.text_input("학부모 연락처", placeholder="010-0000-0000", key="new_parent")
                p2.selectbox("관계", PARENT_RELS, key="new_parent_rel")
                st.text_area("기본 메모 (취약 영역, 목표 등급/대학)", key="new_notes", height=90,
                             help="Enter로 줄을 바꿀 수 있어요.")
                st.checkbox("동명이인이 맞습니다 (같은 이름의 다른 학생)", key="new_dup_ok")
                st.form_submit_button("등록하기", on_click=add_member_cb)
            if "add_msg" in st.session_state:
                kind, msg = st.session_state.pop("add_msg")
                st.warning(msg)

    with col_edit:
        with st.expander("✏️ 학생 정보 수정", expanded=False):
            with engine.connect() as conn:
                m_list_edit = rq("SELECT id, name, group_name, status FROM members ORDER BY id ASC", conn)

            target_edit_id = None if m_list_edit.empty else pick_member(m_list_edit, "edit_pick", "수정할 학생")
            if m_list_edit.empty:
                st.info("등록된 학생이 없습니다.")
            elif target_edit_id is not None:

                with engine.connect() as conn:
                    curr_info = rq(text("SELECT * FROM members WHERE id = :id"), conn, params={"id": target_edit_id}).iloc[0]

                    cur_cls_names = list(rq(
                        text("SELECT c.name FROM class_members cm JOIN classes c ON c.id = cm.class_id WHERE cm.member_id = :m"),
                        conn, params={"m": target_edit_id})["name"])

                with st.form("edit_member_form"):
                    edit_name = st.text_input("학생 이름 *", value=curr_info['name'])
                    edit_group = st.text_input("소속 학교·학년", value=sv(curr_info['group_name']),
                                               placeholder="평택고1, 한광중3")
                    edit_cls = st.multiselect("수강 반", all_names, default=[c for c in cur_cls_names if c in all_names],
                                              format_func=cls_label, accept_new_options=True, select_all=False,
                                              placeholder="반을 고르거나, 새 반 이름을 입력하고 Enter",
                                              help="목록에 없는 반은 이름을 입력하고 Enter를 누르면, 저장할 때 새 반이 함께 만들어져요.")
                    edit_contact = st.text_input("학생 연락처", value=sv(curr_info['contact']))
                    ep1, ep2 = st.columns([2, 1])
                    edit_parent = ep1.text_input("학부모 연락처", value=sv(curr_info['parent_contact']))
                    cur_rel = sv(curr_info['parent_relation'], "-")
                    edit_rel = ep2.selectbox("관계", PARENT_RELS, index=PARENT_RELS.index(cur_rel) if cur_rel in PARENT_RELS else 0)
                    edit_notes = st.text_area("기본 메모", value=sv(curr_info['notes']), height=90)
                    submit_edit = st.form_submit_button("수정사항 저장")

                    if submit_edit and not edit_name.strip():
                        st.warning("학생 이름은 비워 둘 수 없어요.")
                    if submit_edit and edit_name.strip():
                        with engine.begin() as conn:
                            conn.execute(text("""
                                UPDATE members
                                SET name = :name, group_name = :group_name, contact = :contact, notes = :notes,
                                    parent_contact = :pc, parent_relation = :pr
                                WHERE id = :id
                            """), {"name": edit_name, "group_name": edit_group, "contact": edit_contact, "notes": edit_notes,
                                   "pc": edit_parent.strip(), "pr": "" if edit_rel == "-" else edit_rel, "id": target_edit_id})
                            ids_, created_e = resolve_classes(conn, edit_cls)
                            set_member_classes(conn, target_edit_id, ids_)
                        st.session_state["flash"] = ("✅ " + f"'{edit_name}' 학생 정보가 수정되었습니다."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                                                     + created_note(created_e))
                        st.rerun()

    with col_del:
        with st.expander("⚙️ 퇴원 처리 · 삭제", expanded=False):
            with engine.connect() as conn:
                m_list = rq("SELECT id, name, group_name, status FROM members ORDER BY id ASC", conn)

            target_id = None if m_list.empty else pick_member(m_list, "del_pick", "대상 학생")
            if m_list.empty:
                st.info("등록된 인원이 없습니다.")
            elif target_id is not None:

                st.caption("※ 퇴원 처리해도 과거 성적, 출결, 상담 기록은 안전하게 보존됩니다.")
                col_b1, col_b2 = st.columns(2)

                with col_b1:
                    if st.button("🚫 '퇴원' 처리", width="stretch"):
                        with engine.begin() as conn:
                            conn.execute(text("UPDATE members SET status = '퇴원' WHERE id = :id"), {"id": target_id})
                        st.session_state["flash"] = "🚫 퇴원 처리했어요. 명단과 입력 화면에서 숨겨집니다."
                        st.rerun()

                with col_b2:
                    if st.button("🔄 '재원' 복원", width="stretch"):
                        with engine.begin() as conn:
                            conn.execute(text("UPDATE members SET status = '재원' WHERE id = :id"), {"id": target_id})
                        st.session_state["flash"] = "🔄 재원생으로 복원했어요."
                        st.rerun()

                # [수정 18] 잘못 등록한 학생 완전 삭제
                st.divider()
                st.markdown("**🗑️ 잘못 등록한 학생 완전 삭제**")
                with engine.connect() as conn:
                    linked = conn.execute(text("""
                        SELECT (SELECT COUNT(*) FROM attendance WHERE member_id = :id),
                               (SELECT COUNT(*) FROM scores WHERE member_id = :id),
                               (SELECT COUNT(*) FROM logs WHERE member_id = :id),
                               (SELECT COUNT(*) FROM class_members WHERE member_id = :id)
                    """), {"id": int(target_id)}).fetchone()
                n_att, n_sc, n_lg, n_cls = [int(x) for x in linked]
                if n_att + n_sc + n_lg == 0:
                    st.caption("이 학생에게 연결된 출결·성적·상담 기록이 없어 안전하게 지울 수 있어요.")
                else:
                    st.warning(f"이 학생의 출결 {n_att}건, 성적 {n_sc}건, 상담 {n_lg}건도 함께 영구 삭제됩니다. "
                               "그만둔 학생이라면 삭제 대신 '퇴원' 처리를 권해요.")
                confirm_m_del = st.checkbox("위 학생을 완전히 삭제합니다 (되돌릴 수 없음)", key=f"confirm_mdel_{target_id}")
                if st.button("완전 삭제", type="primary", width="stretch", key="member_hard_delete"):
                    if not confirm_m_del:
                        st.warning("삭제하려면 위의 확인 칸을 먼저 체크해 주세요.")
                    else:
                        del_name = m_list[m_list["id"] == target_id].iloc[0]["name"]
                        with engine.begin() as conn:
                            # 출결·성적·상담·반 배정은 ON DELETE CASCADE로 함께 지워짐
                            conn.execute(text("DELETE FROM members WHERE id = :id"), {"id": int(target_id)})
                        st.session_state.pop("del_pick_sel", None)
                        st.session_state["flash"] = f"🗑️ '{del_name}' (ID {target_id}) 학생을 삭제했어요."
                        st.rerun()

    st.divider()
    st.subheader("📋 전체 학생 명단 검색 및 조회")

    with engine.connect() as conn:
        df_members_raw = rq(f"""
            SELECT m.id AS "ID", m.name AS 이름, m.group_name AS "학교·학년",
                   (SELECT string_agg(c.name, ', ' ORDER BY c.name)
                      FROM class_members cm JOIN classes c ON c.id = cm.class_id
                     WHERE cm.member_id = m.id) AS 수강반,
                   m.contact AS 학생_연락처,
                   CASE WHEN COALESCE(m.parent_contact, '') = '' THEN ''
                        ELSE m.parent_contact || CASE WHEN COALESCE(m.parent_relation, '') <> ''
                                                      THEN ' (' || m.parent_relation || ')' ELSE '' END END AS 학부모_연락처,
                   m.notes AS 기본메모
            FROM members m {ACTIVE_ONLY} ORDER BY m.id ASC
        """, conn)

    if df_members_raw.empty:
        st.info("등록된 학생이 없습니다. 새 학생을 등록해 보세요.")
    else:
        f_col1, f_col2 = st.columns([1, 2])
        all_groups = ["전체"] + sorted([g for g in df_members_raw['학교·학년'].dropna().unique() if g])
        selected_grp = f_col1.selectbox("🏫 학교·학년별 필터", all_groups, key="filter_group_list")
        search_kw = f_col2.text_input("🔍 이름·반·메모 검색", placeholder="학생 이름, 반 이름, 메모 키워드를 입력하세요", key="search_kw_list")

        filtered_df = df_members_raw.copy()
        if selected_grp != "전체":
            filtered_df = filtered_df[filtered_df['학교·학년'] == selected_grp]
        if search_kw.strip():
            kw = search_kw.strip()
            filtered_df = filtered_df[
                filtered_df['이름'].str.contains(kw, na=False) |
                filtered_df['기본메모'].str.contains(kw, na=False) |
                filtered_df['수강반'].str.contains(kw, na=False)
            ]

        st.caption(f"검색 결과: 총 **{len(filtered_df)}명** / 전체 {len(df_members_raw)}명")
        # [수정 11] 왼쪽 0,1,2 번호 칸 숨기고, 빈칸의 None은 비워서 표시
        # [수정 52] 표 안에서는 줄바꿈을 ' / '로 이어 한 줄로, 고른 학생은 메모 전체를 아래에 펼침
        show_df = filtered_df.fillna("").copy()
        show_df["기본메모"] = [" / ".join(x for x in sv(v).splitlines() if x.strip()) for v in show_df["기본메모"]]
        ev_mem = student_table(show_df, filtered_df["ID"].tolist(), filtered_df["이름"].tolist(), "member_list_tbl",
                               hint="👆 맨 왼쪽 네모 칸을 누르면 메모 전체를 볼 수 있고, 학생 페이지로도 갈 수 있어요.")
        if ev_mem.selection.rows and ev_mem.selection.rows[0] < len(filtered_df):
            sel_row = filtered_df.iloc[ev_mem.selection.rows[0]]
            if sv(sel_row["기본메모"]).strip():
                with st.container(border=True):
                    st.markdown(f"**📝 {sel_row['이름']} 기본 메모**")
                    st.markdown(md(sv(sel_row["기본메모"]).strip()).replace("\n", "  \n"))

# 2. 출결 체크
elif menu == MENU_ATT:
    back_link()
    st.header("2. 출석 및 수업 참여 관리")
    with engine.connect() as conn:
        # [수정 4] 퇴원생은 입력 목록에서 제외
        members = rq(f"SELECT id, name, group_name FROM members {ACTIVE_ONLY} ORDER BY name ASC", conn)

    if members.empty:
        st.warning("먼저 학생을 등록해 주세요.")
    else:
        status_options = STATUS_OPTIONS

        # ----- [수정 14] 반 단위 출결 한 번에 입력 -----
        st.subheader("🏫 반 단위 출결")
        with engine.connect() as conn:
            classes_df = rq("SELECT id, name FROM classes WHERE active ORDER BY name", conn)
            sched_df = rq("SELECT class_id, weekday, start_time, end_time FROM class_schedules ORDER BY weekday, start_time", conn)
            today_mk = rq(text("SELECT class_id FROM class_events WHERE kind = '보강' AND event_date = :d"),
                                         conn, params={"d": str(today_kst())})

        if classes_df.empty:
            st.info("'반·시간표 관리'에서 반을 만들고 학생을 배정하면, 여기서 반 학생 전체 출결을 한 번에 입력할 수 있어요.")
        else:
            cls_opts = {r["name"]: int(r["id"]) for _, r in classes_df.iterrows()}
            names = list(cls_opts.keys())
            # [수정 59] 사이드바로 새로 들어오면 날짜는 늘 '오늘', 반은 지금 시각에 맞는 반
            #   (예전 날짜가 남아 있다가 오늘 기록이 엉뚱한 날짜로 저장되는 일을 막음)
            came_by_button = st.session_state.pop("_att_nav", False)
            if not came_by_button and st.session_state.get("_prev_menu") != MENU_ATT:
                st.session_state["bulk_date"] = today_kst()
                ts_ = load_sessions(today_kst(), today_kst())
                if not ts_.empty:
                    ts_ = ts_[~ts_["canceled"].astype(bool)].sort_values("start_time")
                if not ts_.empty:
                    # 이미 시작했거나 30분 안에 시작하는 수업 중 가장 늦은 것, 없으면 오늘 첫 수업
                    soon = (datetime.now(KST) + timedelta(minutes=30)).strftime("%H:%M")
                    started = ts_[ts_["start_time"] <= soon]
                    pick_ = (started.iloc[-1] if not started.empty else ts_.iloc[0])["name"]
                    if pick_ in names:
                        st.session_state["bulk_class"] = pick_
            # 처음 들어왔을 때는 오늘 수업이 있는 반을 먼저 골라 둠
            if st.session_state.get("bulk_class") not in names:
                today_ids = set(sched_df[sched_df["weekday"] == today_kst().weekday()]["class_id"]) | set(today_mk["class_id"])
                today_names = [n for n in names if cls_opts[n] in today_ids]
                st.session_state["bulk_class"] = today_names[0] if today_names else names[0]
            if "bulk_date" not in st.session_state:
                st.session_state["bulk_date"] = today_kst()

            b1, b2 = st.columns([2, 1])
            cname = b1.selectbox("반 선택", names, key="bulk_class")
            bdate = b2.date_input("수업 날짜", key="bulk_date")
            if bdate != today_kst():   # [수정 59] 오늘이 아닌 날짜면 눈에 띄게
                st.warning(f"📆 지금 **오늘이 아닌 {bdate.month}/{bdate.day}({WEEKDAYS[bdate.weekday()]})** 기록을 보고 있어요. "
                           f"저장하면 이 날짜로 들어가요.")
            cid = cls_opts[cname]

            my_sched = sched_df[sched_df["class_id"] == cid]
            # [수정 27] 이 날짜가 보강·휴강으로 잡혀 있는지
            with engine.connect() as conn:
                day_ev = rq(text(
                    "SELECT kind, start_time, end_time, memo FROM class_events WHERE class_id = :c AND event_date = :d"
                ), conn, params={"c": cid, "d": str(bdate)})
            mk_ev, cx_ev = day_ev[day_ev["kind"] == "보강"], day_ev[day_ev["kind"] == "휴강"]
            if my_sched.empty:
                st.caption("수업 시간이 아직 등록되지 않은 반입니다.")
            else:
                st.caption(md(f"수업 시간: {schedule_text(my_sched)}"))
            if not mk_ev.empty:
                e0 = mk_ev.iloc[0]
                st.info(md(f"🔁 **보강 수업**으로 잡혀 있는 날이에요 · {sv(e0['start_time'])}~{sv(e0['end_time'])}"
                           + (f" · {sv(e0['memo'])}" if sv(e0["memo"]) else "")))
            elif not cx_ev.empty:
                st.warning(md("🚫 이 날은 **휴강**으로 등록돼 있어요."
                              + (f" ({sv(cx_ev.iloc[0]['memo'])})" if sv(cx_ev.iloc[0]["memo"]) else "")
                              + " 그래도 수업했다면 그대로 저장해도 됩니다."))
            elif not my_sched.empty and bdate.weekday() not in set(my_sched["weekday"]):
                st.warning(f"{bdate.strftime('%m월 %d일')}({WEEKDAYS[bdate.weekday()]})은 이 반의 정규 수업 요일이 아니에요. "
                           "보강이라면 그대로 저장해도 되고, '내 시간표'에서 보강으로 미리 잡아 둘 수도 있어요.")

            with engine.connect() as conn:
                roster = rq(text("""
                    SELECT m.id, m.name, m.group_name
                    FROM class_members cm JOIN members m ON m.id = cm.member_id
                    WHERE cm.class_id = :c AND (m.status = '재원' OR m.status IS NULL)
                    ORDER BY m.name
                """), conn, params={"c": cid})
                existing = rq(text(
                    "SELECT member_id, status, homework_status FROM attendance WHERE class_id = :c AND event_date = :d"
                ), conn, params={"c": cid, "d": str(bdate)})
                # [수정 25] 이 날 검사할 과제: 이 날짜 이전 수업에서 낸 가장 최근 과제
                hw_due = rq(text("""
                    SELECT lesson_date, homework, due_date FROM lessons
                    WHERE class_id = :c AND lesson_date < :d AND COALESCE(homework, '') <> ''
                    ORDER BY lesson_date DESC LIMIT 1
                """), conn, params={"c": cid, "d": str(bdate)})
                hw_due = hw_due[[is_real_hw(h) for h in hw_due["homework"]]]   # [수정 61] '없음'은 빼기

            if roster.empty:
                st.info("이 반에 배정된 학생이 없습니다. '반·시간표 관리 → ③ 학생 배정'에서 추가해 주세요.")
            else:
                prev = dict(zip(existing["member_id"], existing["status"]))
                prev_hw = {m: (sv(h) or "-") for m, h in zip(existing["member_id"], existing["homework_status"])}
                if not hw_due.empty:
                    h0 = hw_due.iloc[0]
                    due_txt = f" · 제출 {sv(h0['due_date'])[5:].replace('-', '/')}" if sv(h0["due_date"]) else ""
                    st.info(md(f"📝 **검사할 과제** ({h0['lesson_date'][5:].replace('-', '/')} 수업): "
                               f"{h0['homework']}{due_txt}  \n표의 '과제' 칸에서 완료 / 미흡 / 안 함을 골라 주세요. 오늘 검사하지 않으면 '검사 생략'."))
                # [수정 63] 과제 칸을 한 번에 채우기 (저장 전이라 예외 학생만 고치고 저장하면 됨)
                fill_key = f"hwfill_{cid}_{bdate}"
                fill_val = st.session_state.get(fill_key)
                if not hw_due.empty:
                    hf1, hf2, hf3 = st.columns([1, 1, 2])
                    if hf1.button("✅ 과제 모두 '완료'로", key=f"hwall_ok_{cid}_{bdate}", width="stretch"):
                        st.session_state[fill_key] = "완료"
                        st.rerun()
                    if hf2.button("📝 모두 '검사 생략'으로", key=f"hwall_skip_{cid}_{bdate}", width="stretch"):
                        st.session_state[fill_key] = "검사 생략"
                        st.rerun()
                    if fill_val:
                        hf3.markdown(f"<div style='padding-top:0.5rem;color:#2e7d4f'>표의 과제 칸을 모두 '{fill_val}'(으)로 채웠어요. "
                                     f"예외 학생만 바꾸고 저장하세요.</div>", unsafe_allow_html=True)
                edit_df = pd.DataFrame({
                    "학생ID": roster["id"],
                    "이름": roster["name"],
                    "소속": roster["group_name"].fillna(""),
                    "출결": [prev.get(i, "출석") for i in roster["id"]],
                    "과제": [fill_val if fill_val else prev_hw.get(i, "-") for i in roster["id"]],
                })
                if prev:
                    st.caption("✅ 이 날짜에 저장된 출결을 불러왔어요. 고친 뒤 다시 저장하면 덮어씁니다.")
                else:
                    st.caption("모두 '출석'으로 채워 두었어요. 지각·결석인 학생만 바꾸고 저장하세요.")

                edited = st.data_editor(
                    edit_df,
                    column_config={
                        "학생ID": None,
                        "출결": st.column_config.SelectboxColumn("출결", options=STATUS_OPTIONS, required=True),
                        "과제": st.column_config.SelectboxColumn("과제", options=HW_OPTIONS, required=True,
                                                               help="지난 시간 과제 검사 결과. 검사할 과제가 없으면 '-', 과제는 있었지만 검사를 안 했으면 '검사 생략'"),
                    },
                    disabled=["이름", "소속"],
                    hide_index=True,
                    width="stretch",
                    key=f"bulk_editor_{cid}_{bdate}_{fill_val or ''}",
                )
                if st.button(f"💾 {cname} 출결·과제 {len(edited)}명 한 번에 저장", type="primary"):
                    # [수정 65] 학생마다 따로 오가지 않고 한 번에 지우고 한 번에 넣음
                    rows_ = [{"m": int(r["학생ID"]), "d": str(bdate), "s": r["출결"], "c": cid,
                              "h": "" if sv(r["과제"], "-") == "-" else r["과제"]} for _, r in edited.iterrows()]
                    with engine.begin() as conn:
                        conn.execute(text(
                            "DELETE FROM attendance WHERE event_date = :d AND class_id = :c AND member_id = ANY(:ms)"
                        ), {"d": str(bdate), "c": cid, "ms": [r_["m"] for r_ in rows_]})
                        conn.execute(text("""
                            INSERT INTO attendance (member_id, event_date, status, class_id, homework_status)
                            VALUES (:m, :d, :s, :c, :h)
                        """), rows_)
                    st.session_state.pop(fill_key, None)
                    counts = edited["출결"].value_counts()
                    hw_txt = hw_summary(edited)
                    st.success(f"{cname} {bdate} 출결 저장 완료 · " + ", ".join(f"{k} {v}명" for k, v in counts.items())
                               + (f"  |  과제: {hw_txt}" if hw_txt else ""))

            # ----- [수정 56] 결석생 개별 보강 잡기 -----
            with engine.connect() as conn:
                absent_df = rq(text("""
                    SELECT a.member_id, m.name, a.status FROM attendance a JOIN members m ON m.id = a.member_id
                    WHERE a.class_id = :c AND a.event_date = :d AND a.status IN ('결석', '보강완료') ORDER BY m.name
                """), conn, params={"c": cid, "d": str(bdate)})
            if not absent_df.empty:
                mk_tasks = load_tasks("WHERE t.kind = '개별 보강' AND t.origin_date = :d AND t.class_id = :c",
                                      {"d": str(bdate), "c": cid})
                st.markdown(f"#### 🙋 {bdate.month}/{bdate.day} 결석생 개별 보강")
                st.caption("보강 날을 잡아 두면 그날 '오늘' 화면에 떠요. 보강 후 '완료'를 누르면 이 날 출결이 '보강완료'로 바뀌어요.")
                for ab in absent_df.itertuples():
                    has = mk_tasks[mk_tasks["member_id"] == ab.member_id]
                    if not has.empty:
                        h_ = has.iloc[0]
                        mth_ = sv(h_["method"])
                        if mth_ == MK_SKIP:   # [수정 64]
                            st.markdown(f"**{ab.name}** · ⏭️ 보강 안 함" + (f" · {md(sv(h_['memo']))}" if sv(h_['memo']) else ""))
                        else:
                            state_ = ("✅ 보강 완료" if bool(h_["done"]) else "📌 보강 잡힘") + (f" ({MK_ICONS.get(mth_, '')} {mth_})" if mth_ else "")
                            st.markdown(f"**{ab.name}** · {state_} · {_d_label(h_['due_date'])}"
                                        + (f" {sv(h_['start_time'])}" if sv(h_['start_time']) else "")
                                        + (f" · {md(sv(h_['memo']))}" if sv(h_['memo']) else ""))
                    elif ab.status == "보강완료":
                        st.markdown(f"**{ab.name}** · ✅ 보강완료로 기록됨")
                    else:
                        with st.form(f"mk_form_{cid}_{bdate}_{ab.member_id}", border=True):
                            st.markdown(f"**{ab.name}** · 결석 → 개별 보강 잡기")
                            x0, x1, x2, x3 = st.columns([1.3, 1, 0.9, 1.6])
                            mk_w = x0.radio("방식", MK_METHODS, horizontal=True, key=f"mkw_{cid}_{bdate}_{ab.member_id}",
                                            help="동영상·자료는 보낸 날이나 '확인할 날'로 날짜를 잡으세요. "
                                                 "'보강 안 함'은 결석은 그대로 두고 메모에 사유만 남겨요 (날짜·시간은 안 써도 돼요).")
                            mk_d = x1.date_input("날짜", value=max(bdate, today_kst()) + timedelta(days=1))
                            mk_t = x2.time_input("시간 (선택)", value=None, step=300)
                            mk_m = x3.text_input("메모 (선택)", placeholder="보강 내용 / 보강 안 하면 그 사유")
                            if st.form_submit_button("📌 개별 보강 잡기", type="primary"):
                                skip_ = mk_w == MK_SKIP
                                with engine.begin() as conn:
                                    conn.execute(text("""
                                        INSERT INTO student_tasks (member_id, kind, method, due_date, start_time, memo, class_id,
                                                                   origin_date, done, done_date)
                                        VALUES (:m, '개별 보강', :w, :d, :t, :mm, :c, :o, :dn, :dd)
                                    """), {"m": int(ab.member_id), "w": mk_w,
                                           "d": str(today_kst()) if skip_ else str(mk_d),
                                           "t": None if skip_ else (mk_t.strftime("%H:%M") if mk_t else None),
                                           "mm": mk_m.strip(), "c": cid, "o": str(bdate),
                                           "dn": skip_, "dd": str(today_kst()) if skip_ else None})
                                st.session_state["flash"] = (f"⏭️ {ab.name} 보강 안 함으로 정리했어요. 출결은 '결석' 그대로예요." if skip_ else
                                                             f"📌 {ab.name} {mk_w} 보강을 {josa(f'{mk_d.month}/{mk_d.day}({WEEKDAYS[mk_d.weekday()]})', '으로', '로')} 잡았어요.")
                                st.rerun()

            # ----- [수정 19] 수업 내용 · 과제 -----
            st.markdown(f"#### 📖 {bdate.strftime('%m월 %d일')}({WEEKDAYS[bdate.weekday()]}) 수업 내용 · 과제")
            with engine.connect() as conn:
                cur_ls = rq(text(
                    "SELECT content, homework, due_date, notes FROM lessons WHERE class_id = :c AND lesson_date = :d"
                ), conn, params={"c": cid, "d": str(bdate)})
                past_ls = rq(text("""
                    SELECT lesson_date AS 날짜, content AS 수업내용, homework AS 과제, due_date AS 제출일, notes AS 메모
                    FROM lessons WHERE class_id = :c ORDER BY lesson_date DESC LIMIT 30
                """), conn, params={"c": cid})

            # 과제 제출일 기본값: 이 반의 다음 수업 날짜
            next_class = None
            reg_days = set(int(w) for w in my_sched["weekday"]) if not my_sched.empty else set()
            for k in range(1, 15):
                d2 = bdate + timedelta(days=k)
                if d2.weekday() in reg_days:
                    next_class = d2
                    break

            has_ls = not cur_ls.empty
            c_val = cur_ls.iloc[0] if has_ls else None
            if has_ls:
                st.caption("✅ 이 날짜에 저장된 수업 기록을 불러왔어요. 고친 뒤 저장하면 덮어씁니다.")
            due_default = None
            if has_ls and sv(c_val["due_date"]):
                try:
                    due_default = datetime.strptime(c_val["due_date"], "%Y-%m-%d").date()
                except ValueError:
                    due_default = None
            elif not has_ls:
                due_default = next_class

            with st.form(f"lesson_form_{cid}_{bdate}"):
                l_content = st.text_area("수업 내용", value=sv(c_val["content"]) if has_ls else "",
                                         placeholder="오늘 수업한 내용을 적어 주세요. (작품·단원, 진도 등)", height=90)
                l_hw = st.text_area("과제", value=sv(c_val["homework"]) if has_ls else "",
                                    placeholder="내준 과제를 적어 주세요. (교재 쪽수, 문제 범위 등)", height=70)
                f1, f2 = st.columns([1, 2])
                l_due = f1.date_input("과제 제출일", value=due_default,
                                      help="기본값은 이 반의 다음 수업 날짜예요. 과제가 없으면 비워 두세요.")
                l_notes = f2.text_input("메모 (선택)", value=sv(c_val["notes"]) if has_ls else "",
                                        placeholder="다음 시간에 기억할 것 (진도 상황 등)")
                g1, g2 = st.columns([1, 1])
                save_ls = g1.form_submit_button("📖 수업 기록 저장", type="primary", width="stretch")
                del_ls = False
                if has_ls:
                    confirm_ls_del = g2.checkbox("이 날짜 수업 기록 삭제")
                    del_ls = g2.form_submit_button("기록 삭제")
            if save_ls:
                if not l_content.strip() and not l_hw.strip():
                    st.warning("수업 내용이나 과제 중 하나는 입력해 주세요.")
                else:
                    with engine.begin() as conn:
                        conn.execute(text("""
                            INSERT INTO lessons (class_id, lesson_date, content, homework, due_date, notes)
                            VALUES (:c, :d, :ct, :hw, :due, :nt)
                            ON CONFLICT (class_id, lesson_date)
                            DO UPDATE SET content = EXCLUDED.content, homework = EXCLUDED.homework,
                                          due_date = EXCLUDED.due_date, notes = EXCLUDED.notes
                        """), {"c": cid, "d": str(bdate), "ct": l_content.strip(), "hw": l_hw.strip(),
                               "due": str(l_due) if (l_due and is_real_hw(l_hw)) else None, "nt": l_notes.strip()})
                    st.session_state["flash"] = f"📖 {cname} {bdate.strftime('%m/%d')} 수업 기록을 저장했어요."
                    st.session_state["ls_saved"] = (cid, str(bdate), datetime.now(KST).strftime("%H:%M"))
                    st.rerun()
            # [수정 61] 저장 결과를 알림(잠깐 뜨는 것)뿐 아니라 이 자리에 남겨서 확실히 보이게
            ls_ok = st.session_state.get("ls_saved")
            if ls_ok and ls_ok[0] == cid and ls_ok[1] == str(bdate) and has_ls:
                st.success(f"✅ {bdate.month}/{bdate.day}({WEEKDAYS[bdate.weekday()]}) {cname} 수업 기록이 저장돼 있어요. "
                           f"(저장 {ls_ok[2]})")
            if del_ls:
                if not confirm_ls_del:
                    st.warning("삭제하려면 '이 날짜 수업 기록 삭제'를 먼저 체크해 주세요.")
                else:
                    with engine.begin() as conn:
                        conn.execute(text("DELETE FROM lessons WHERE class_id = :c AND lesson_date = :d"),
                                     {"c": cid, "d": str(bdate)})
                    st.session_state["flash"] = "🗑️ 수업 기록을 삭제했어요."
                    st.rerun()

            # [수정 38] 지난 수업 기록: 표 대신 카드로 — 긴 내용도 잘리지 않고 다 보이게
            def open_lesson_date(d_str):
                st.session_state["bulk_date"] = datetime.strptime(d_str, "%Y-%m-%d").date()

            with st.expander(f"📚 {cname} 지난 수업 기록 ({len(past_ls)}회)"):
                if past_ls.empty:
                    st.caption("아직 저장된 수업 기록이 없습니다.")
                else:
                    for k_, l_ in enumerate(past_ls.itertuples()):
                        ld = datetime.strptime(l_.날짜, "%Y-%m-%d").date()
                        is_cur = ld == bdate
                        with st.container(border=True):
                            h1, h2 = st.columns([4, 1.3])
                            h1.markdown(f"**{ld.month}/{ld.day}({WEEKDAYS[ld.weekday()]})**"
                                        + ("　`지금 열려 있는 날짜`" if is_cur else ""))
                            if not is_cur:
                                h2.button("✏️ 이 날 기록 열기", key=f"open_ls_{cid}_{l_.날짜}",
                                          on_click=open_lesson_date, args=(l_.날짜,), width="stretch")
                            st.markdown(md(f"📖 **수업 내용**  \n{sv(l_.수업내용, '-')}"))
                            if sv(l_.과제):
                                due_ = sv(l_.제출일)
                                st.markdown(md(f"📝 **과제**" + (f" (제출 {due_[5:].replace('-', '/')})" if due_ else "")
                                               + f"  \n{sv(l_.과제)}"))
                            if sv(l_.메모):
                                st.caption(md(f"메모: {sv(l_.메모)}"))

        st.divider()
        col_att_add, col_att_edit = st.columns([1.2, 1])
        member_dict = {f"[{sv(row['group_name'], '소속 없음')}] {row['name']} (ID:{row['id']})": row['id'] for _, row in members.iterrows()}

        with col_att_add:
            with st.expander("➕ 학생 한 명씩 입력 (보강·개별 수업)", expanded=False):
                with st.form("attendance_form"):
                    target_member = st.selectbox("학생 선택", list(member_dict.keys()), key="att_add_target")
                    att_date = st.date_input("날짜", today_kst(), key="att_add_date")
                    status = st.radio("상태", status_options, horizontal=True)
                    submit_att = st.form_submit_button("출결 저장")

                    if submit_att:
                        m_id = member_dict[target_member]
                        with engine.begin() as conn:
                            conn.execute(text("""
                                INSERT INTO attendance (member_id, event_date, status)
                                VALUES (:member_id, :event_date, :status)
                            """), {"member_id": m_id, "event_date": str(att_date), "status": status})
                        st.session_state["flash"] = "✅ " + "출결이 클라우드에 저장되었습니다."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                        st.rerun()

        with col_att_edit:
            with st.expander("✏️/🗑️ 출결 수정 및 삭제", expanded=False):
                with engine.connect() as conn:
                    att_for_edit = rq("""
                        SELECT a.id, a.event_date, a.status, m.name, m.group_name
                        FROM attendance a
                        JOIN members m ON a.member_id = m.id
                        ORDER BY a.id DESC LIMIT 50
                    """, conn)

                if att_for_edit.empty:
                    st.info("수정할 출결 데이터가 없습니다.")
                else:
                    att_opts = {
                        f"[{row['event_date']}] {row['name']} - {row['status']} (ID:{row['id']})": row['id']
                        for _, row in att_for_edit.iterrows()
                    }
                    selected_att_label = st.selectbox("수정/삭제할 출결 선택", list(att_opts.keys()))
                    selected_att_id = att_opts[selected_att_label]
                    target_att = att_for_edit[att_for_edit['id'] == selected_att_id].iloc[0]

                    with st.form("att_edit_form"):
                        try:
                            curr_dt = datetime.strptime(target_att['event_date'], "%Y-%m-%d").date()
                        except (ValueError, TypeError):
                            curr_dt = today_kst()
                        ed_att_date = st.date_input("날짜 수정", curr_dt)
                        curr_status_idx = status_options.index(target_att['status']) if target_att['status'] in status_options else 0
                        ed_att_status = st.radio("상태 수정", status_options, index=curr_status_idx, horizontal=True)

                        # [수정 6] 삭제는 체크해야만 실행
                        confirm_att_del = st.checkbox("이 출결 기록을 삭제합니다 (되돌릴 수 없음)")

                        btn_c1, btn_c2 = st.columns(2)
                        save_att = btn_c1.form_submit_button("수정 저장")
                        del_att = btn_c2.form_submit_button("기록 삭제", type="primary")

                        if save_att:
                            with engine.begin() as conn:
                                conn.execute(text("UPDATE attendance SET event_date = :dt, status = :st WHERE id = :id"),
                                             {"dt": str(ed_att_date), "st": ed_att_status, "id": selected_att_id})
                            st.session_state["flash"] = "✅ " + "출결이 수정되었습니다."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                            st.rerun()

                        if del_att:
                            if not confirm_att_del:
                                st.warning("삭제하려면 위의 확인 칸을 먼저 체크해 주세요.")
                            else:
                                with engine.begin() as conn:
                                    conn.execute(text("DELETE FROM attendance WHERE id = :id"), {"id": selected_att_id})
                                st.session_state["flash"] = "✅ " + "출결이 삭제되었습니다."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                                st.rerun()

        st.divider()
        st.subheader("🕒 최근 등록된 출결 (최신 10건)")
        with engine.connect() as conn:
            recent_att = rq("""
                SELECT a.event_date AS 날짜, m.name AS 이름, m.group_name AS 소속,
                       COALESCE(c.name, '') AS 반, a.status AS 출결상태,
                       COALESCE(a.homework_status, '') AS 과제, a.member_id
                FROM attendance a
                JOIN members m ON a.member_id = m.id
                LEFT JOIN classes c ON c.id = a.class_id
                ORDER BY a.id DESC LIMIT 10
            """, conn)
        if not recent_att.empty:
            student_table(recent_att.drop(columns=["member_id"]).fillna(""), recent_att["member_id"].tolist(),
                          recent_att["이름"].tolist(), "att_recent_tbl")

# 3. 성적 입력 — 시험 종류별 [수정 21]
elif menu == MENU_SCORE:
    back_link()
    st.header("📝 성적 및 국어 평가")
    with engine.connect() as conn:
        members = rq(f"SELECT id, name, group_name FROM members {ACTIVE_ONLY} ORDER BY name ASC", conn)

    if members.empty:
        st.warning("먼저 학생을 등록해 주세요.")
    else:
        member_dict = {f"[{sv(row['group_name'], '소속 없음')}] {row['name']} (ID:{row['id']})": int(row['id']) for _, row in members.iterrows()}
        ss = st.session_state

        exam_type = st.radio("시험 종류", EXAM_TYPES, horizontal=True, key="exam_type_sel",
                             format_func=lambda x: f"{EXAM_ICONS[x]} {x}")
        st.caption(EXAM_HELP[exam_type])

        def insert_score(row):
            data = dict(SCORE_DEFAULTS)
            data.update(row)
            with engine.begin() as conn:
                conn.execute(text("""
                    INSERT INTO scores (member_id, record_date, category, score, feedback,
                        reading_score, literature_score, grammar_score, wrong_questions,
                        exam_type, max_score, grade, percentile, exam_scope, school_term,
                        objective_score, essay_score, school_avg, class_id, quiz_format)
                    VALUES (:member_id, :record_date, :category, :score, :feedback,
                        :reading_score, :literature_score, :grammar_score, :wrong_questions,
                        :exam_type, :max_score, :grade, :percentile, :exam_scope, :school_term,
                        :objective_score, :essay_score, :school_avg, :class_id, :quiz_format)
                """), data)

        def already_saved(mid, d, cat, etype):
            with engine.connect() as conn:
                return conn.execute(text("""
                    SELECT COUNT(*) FROM scores
                    WHERE member_id = :m AND record_date = :d AND category = :c AND COALESCE(exam_type, '모의고사') = :t
                """), {"m": mid, "d": str(d), "c": cat, "t": etype}).scalar() > 0

        def reset(values):
            for k, v in values.items():
                ss[k] = v

        # ---------- ① 모의고사 ----------
        def next_student(key):
            """[수정 58] 저장하면 (좁힌) 목록의 다음 학생으로 넘어감"""
            opts_ = ss.get("_sc_opts") or []
            cur_ = ss.get(key)
            if cur_ in opts_ and opts_.index(cur_) + 1 < len(opts_):
                nxt = opts_[opts_.index(cur_) + 1]
                ss[key] = nxt
                ss.flash = ss.get("flash", "") + f"  ➡️ 다음: {nxt.split('] ')[-1].split(' (ID')[0]}"
            elif cur_ in opts_ and len(opts_) > 1:
                ss.flash = ss.get("flash", "") + "  ✅ 목록의 마지막 학생이에요."

        def cb_mock():
            cat = ss.mk_cat.strip()
            # [수정 49] 아는 과목만 적고, 모르는 과목은 빈칸('-')으로
            r_, l_, g_ = ss.get("mk_r"), ss.get("mk_l"), ss.get("mk_g")
            mid = member_dict[ss.mk_stu]
            if not cat:
                ss.sc_msg = "시험 이름을 입력해 주세요."
                return
            if ss.get("mk_total") is not None and not any((r_, l_, g_)):
                r_, l_, g_ = None, None, None      # 과목이 모두 0/빈칸이면 '모름'으로 저장
            total, err = mock_total(r_, l_, g_, ss.get("mk_total"))
            if err:
                ss.sc_msg = err
                return
            if already_saved(mid, ss.mk_date, cat, "모의고사"):
                ss.sc_msg = "이 학생의 같은 날짜·같은 시험 성적이 이미 있어요. 고치려면 아래 '저장된 성적 수정·삭제'를 이용하세요."
                return
            insert_score(dict(member_id=mid, record_date=str(ss.mk_date), category=cat, score=total,
                              feedback=ss.mk_fb.strip(), reading_score=r_, literature_score=l_,
                              grammar_score=g_, wrong_questions=ss.mk_wrong.strip(), exam_type="모의고사",
                              max_score=100.0, grade="" if ss.mk_grade == "-" else ss.mk_grade,
                              percentile=ss.mk_pct))
            ss.flash = f"📊 {ss.mk_stu.split('] ')[-1].split(' (ID')[0]} · {cat} {total:g}점 저장했어요."
            # 시험 이름·날짜는 남겨 두고 점수 칸만 비워서, 다음 학생을 바로 입력할 수 있게
            reset({"mk_r": None, "mk_l": None, "mk_g": None, "mk_total": None, "mk_grade": "-", "mk_pct": None, "mk_wrong": "", "mk_fb": ""})
            next_student("mk_stu")

        # ---------- ② 학교 내신 ----------
        def cb_school():
            mid = member_dict[ss.ns_stu]
            score = ss.ns_score
            if score is None and (ss.ns_obj is not None or ss.ns_essay is not None):
                score = (ss.ns_obj or 0) + (ss.ns_essay or 0)
            if score is None:
                ss.sc_msg = "점수를 입력해 주세요. (객관식·서술형만 적으면 합계가 점수가 됩니다)"
                return
            if score > ss.ns_max:
                ss.sc_msg = f"점수({score:g})가 만점({ss.ns_max:g})보다 커요. 다시 확인해 주세요."
                return
            cat = f"{ss.ns_date.year} {ss.ns_term}" + (f" {ss.ns_subject.strip()}" if ss.ns_subject.strip() else "")
            if already_saved(mid, ss.ns_date, cat, "학교 내신"):
                ss.sc_msg = "이 학생의 같은 시험 성적이 이미 있어요. 고치려면 아래 '저장된 성적 수정·삭제'를 이용하세요."
                return
            insert_score(dict(member_id=mid, record_date=str(ss.ns_date), category=cat, score=score,
                              feedback=ss.ns_fb.strip(), wrong_questions=ss.ns_wrong.strip(), exam_type="학교 내신",
                              max_score=ss.ns_max, grade=ss.ns_grade.strip(), exam_scope=ss.ns_scope.strip(),
                              school_term=ss.ns_term, objective_score=ss.ns_obj, essay_score=ss.ns_essay,
                              school_avg=ss.ns_avg))
            ss.flash = f"🏫 {ss.ns_stu.split('] ')[-1].split(' (ID')[0]} · {cat} {score:g}/{ss.ns_max:g}점 저장했어요."
            # 학기·과목·범위·학교 평균은 남겨 두고 학생별 칸만 비움
            reset({"ns_score": None, "ns_obj": None, "ns_essay": None, "ns_grade": "", "ns_wrong": "", "ns_fb": ""})
            next_student("ns_stu")

        # ---------- ④ 기타 ----------
        def cb_etc():
            mid = member_dict[ss.et_stu]
            cat = ss.et_cat.strip()
            if not cat:
                ss.sc_msg = "시험 이름을 입력해 주세요."
                return
            if ss.et_score is None:
                ss.sc_msg = "점수를 입력해 주세요."
                return
            if ss.et_score > ss.et_max:
                ss.sc_msg = f"점수({ss.et_score:g})가 만점({ss.et_max:g})보다 커요."
                return
            if already_saved(mid, ss.et_date, cat, "기타"):
                ss.sc_msg = "이 학생의 같은 시험 성적이 이미 있어요."
                return
            insert_score(dict(member_id=mid, record_date=str(ss.et_date), category=cat, score=ss.et_score,
                              max_score=ss.et_max, feedback=ss.et_fb.strip(), exam_type="기타",
                              exam_scope=ss.et_scope.strip()))
            ss.flash = f"📁 {cat} {ss.et_score:g}/{ss.et_max:g}점 저장했어요."
            reset({"et_score": None, "et_fb": ""})
            next_student("et_stu")

        for k, v in {"mk_r": None, "mk_l": None, "mk_g": None, "mk_total": None, "mk_pct": None,
                     "ns_score": None, "ns_obj": None, "ns_essay": None, "et_score": None}.items():
            ss.setdefault(k, v)

        # [수정 58] 학교·학년 / 수강반으로 학생 목록 좁히기 (모의고사·내신·기타)
        stu_opts = list(member_dict.keys())
        if exam_type != "수업 테스트":
            with engine.connect() as conn:
                sc_cm = rq("""
                    SELECT cm.member_id, c.name FROM class_members cm JOIN classes c ON c.id = cm.class_id
                    WHERE c.active ORDER BY c.name
                """, conn)
            sf1, sf2, sf3 = st.columns([1, 1, 1.2])
            sc_groups = sorted({sv(g) for g in members["group_name"] if sv(g)})
            g_f = sf1.selectbox("학교·학년으로 좁히기", ["전체"] + sc_groups, key="sc_f_grp")
            c_f = sf2.selectbox("수강반으로 좁히기", ["전체"] + sorted(set(sc_cm["name"])), key="sc_f_cls")
            allowed = set(members["id"])
            if g_f != "전체":
                allowed &= set(members[members["group_name"].fillna("") == g_f]["id"])
            if c_f != "전체":
                allowed &= set(sc_cm[sc_cm["name"] == c_f]["member_id"])
            narrowed = [lb for lb, i in member_dict.items() if i in allowed]
            if narrowed:
                stu_opts = narrowed
                if g_f != "전체" or c_f != "전체":
                    sf3.markdown(f"<div style='padding-top:2.1rem;color:#5f6475'>👥 {len(narrowed)}명만 보여요</div>",
                                 unsafe_allow_html=True)
            else:
                sf3.markdown("<div style='padding-top:2.1rem;color:#d33'>맞는 학생이 없어 전체를 보여요</div>",
                             unsafe_allow_html=True)
            ss["_sc_opts"] = stu_opts
            stu_key = {"모의고사": "mk_stu", "학교 내신": "ns_stu", "기타": "et_stu"}[exam_type]
            if ss.get(stu_key) not in stu_opts:
                ss.pop(stu_key, None)

        st.markdown(f"#### {EXAM_ICONS[exam_type]} {exam_type} 기록")

        if exam_type == "모의고사":
            with st.form("form_mock"):
                c1, c2 = st.columns([2, 1])
                c1.selectbox(f"학생 선택 ({len(stu_opts)}명)", stu_opts, key="mk_stu")
                c2.date_input("시험 일자", today_kst(), key="mk_date")
                st.text_input("시험 이름 *", placeholder="시험 이름을 적어 주세요. (시행 월, 주관 기관 등)", key="mk_cat")
                a, b, c, d = st.columns(4)
                a.number_input("독서와 작문", min_value=0.0, max_value=100.0, value=None, step=0.5, key="mk_r",
                               placeholder="모르면 비워 두기")
                b.number_input("문학", min_value=0.0, max_value=100.0, value=None, step=0.5, key="mk_l",
                               placeholder="모르면 비워 두기")
                c.number_input("화법과 언어", min_value=0.0, max_value=100.0, value=None, step=0.5, key="mk_g",
                               placeholder="모르면 비워 두기")
                d.number_input("총점", min_value=0.0, max_value=100.0, value=None, step=0.5, key="mk_total",
                               placeholder="비우면 세 과목 합계",
                               help="세 과목을 다 적으면 비워 둬도 돼요. 과목 점수를 일부만 알면 총점을 꼭 적어 주세요.")
                e1, e2 = st.columns(2)
                e1.selectbox("등급", ["-"] + [f"{i}등급" for i in range(1, 10)], key="mk_grade")
                e2.number_input("백분위 (선택)", min_value=0.0, max_value=100.0, step=1.0, key="mk_pct")
                st.text_input("틀린 문항 번호 / 취약 제재", key="mk_wrong")
                st.text_area("피드백 및 처방", key="mk_fb", height=80)
                st.caption("아는 점수만 적으면 돼요. 모르는 과목은 '-'로 남아요. 저장하면 시험 이름·날짜는 남고 점수 칸만 비워져서 다음 학생을 바로 입력할 수 있어요.")
                st.form_submit_button("💾 모의고사 성적 저장", type="primary", on_click=cb_mock)

        elif exam_type == "학교 내신":
            with st.form("form_school"):
                c1, c2 = st.columns([2, 1])
                c1.selectbox(f"학생 선택 ({len(stu_opts)}명)", stu_opts, key="ns_stu")
                c2.date_input("시험 일자", today_kst(), key="ns_date")
                t1, t2 = st.columns(2)
                t1.selectbox("시험", SCHOOL_TERMS, index=3, key="ns_term")
                t2.text_input("과목", placeholder="과목 이름", key="ns_subject")
                st.text_area("시험 범위", placeholder="시험 범위를 적어 주세요. (단원, 작품, 학습지 등)", key="ns_scope", height=68)
                s1, s2, s3, s4 = st.columns(4)
                s1.number_input("점수 *", min_value=0.0, max_value=200.0, step=0.5, key="ns_score")
                s2.number_input("만점", min_value=1.0, max_value=200.0, value=100.0, step=1.0, key="ns_max")
                s3.number_input("객관식 (선택)", min_value=0.0, max_value=200.0, step=0.5, key="ns_obj")
                s4.number_input("서술형 (선택)", min_value=0.0, max_value=200.0, step=0.5, key="ns_essay")
                g1, g2 = st.columns(2)
                g1.text_input("등급 / 성취도 (선택)", placeholder="2등급, B 등", key="ns_grade")
                g2.number_input("학교 평균 (선택)", min_value=0.0, max_value=200.0, value=None, step=0.1, key="ns_avg")
                st.text_input("틀린 문항 / 취약 부분", key="ns_wrong")
                st.text_area("피드백 및 처방", key="ns_fb", height=80)
                st.caption("저장하면 시험·과목·범위·학교 평균은 남고 학생별 칸만 비워져요.")
                st.form_submit_button("💾 내신 성적 저장", type="primary", on_click=cb_school)

        elif exam_type == "수업 테스트":
            with engine.connect() as conn:
                qz_classes = rq("SELECT id, name FROM classes WHERE active ORDER BY name", conn)
                qz_sched = rq("SELECT class_id, weekday FROM class_schedules", conn)
            if qz_classes.empty:
                st.info("'반·시간표 관리'에서 반을 만들고 학생을 배정하면, 반 학생 전체 테스트 점수를 한 번에 입력할 수 있어요.")
            else:
                q_opts = {r["name"]: int(r["id"]) for _, r in qz_classes.iterrows()}
                q_names = list(q_opts.keys())
                if ss.get("qz_class") not in q_names:
                    today_ids = set(qz_sched[qz_sched["weekday"] == today_kst().weekday()]["class_id"])
                    t_names = [n for n in q_names if q_opts[n] in today_ids]
                    ss.qz_class = t_names[0] if t_names else q_names[0]
                k1, k2 = st.columns([2, 1])
                q_cname = k1.selectbox("반 선택", q_names, key="qz_class")
                q_date = k2.date_input("테스트 날짜", today_kst(), key="qz_date")
                q_cid = q_opts[q_cname]
                m1, m2, m3 = st.columns([2, 1, 1])
                q_name = m1.text_input("테스트 이름 / 범위 *", placeholder="테스트 이름이나 범위를 적어 주세요.", key="qz_name").strip()
                q_fmt = m2.selectbox("유형", QUIZ_FORMATS, key="qz_fmt")
                q_total = m3.number_input("전체 문항 수", min_value=1, max_value=200, value=10, step=1, key="qz_total")

                with engine.connect() as conn:
                    q_roster = rq(text("""
                        SELECT m.id, m.name, m.group_name
                        FROM class_members cm JOIN members m ON m.id = cm.member_id
                        WHERE cm.class_id = :c AND (m.status = '재원' OR m.status IS NULL)
                        ORDER BY m.name
                    """), conn, params={"c": q_cid})
                    q_prev = rq(text("""
                        SELECT member_id, score, feedback FROM scores
                        WHERE exam_type = '수업 테스트' AND class_id = :c AND record_date = :d AND category = :n
                    """), conn, params={"c": q_cid, "d": str(q_date), "n": q_name})

                if q_roster.empty:
                    st.info("이 반에 배정된 학생이 없습니다. '반·시간표 관리 → ③ 학생 배정'에서 추가해 주세요.")
                else:
                    prev_sc = dict(zip(q_prev["member_id"], q_prev["score"]))
                    prev_fb = dict(zip(q_prev["member_id"], q_prev["feedback"].fillna("")))
                    q_df = pd.DataFrame({
                        "학생ID": q_roster["id"],
                        "이름": q_roster["name"],
                        "소속": q_roster["group_name"].fillna(""),
                        "맞은 개수": [prev_sc.get(i) for i in q_roster["id"]],
                        "메모": [prev_fb.get(i, "") for i in q_roster["id"]],
                    })
                    q_df["맞은 개수"] = pd.to_numeric(q_df["맞은 개수"], errors="coerce")
                    if not q_prev.empty:
                        st.caption(f"✅ 이 반·날짜·테스트로 저장된 점수 {len(q_prev)}명을 불러왔어요. 고친 뒤 저장하면 덮어씁니다.")
                    else:
                        st.caption("맞은 개수만 적고 저장하세요. 빈칸으로 둔 학생(결석·미응시)은 저장되지 않아요.")
                    q_edit = st.data_editor(
                        q_df,
                        column_config={
                            "학생ID": None,
                            "맞은 개수": st.column_config.NumberColumn("맞은 개수", min_value=0, max_value=int(q_total), step=1,
                                                                    help=f"0 ~ {int(q_total)}"),
                            "메모": st.column_config.TextColumn("메모", help="자주 틀린 개념, 재시험 여부 등"),
                        },
                        disabled=["이름", "소속"],
                        hide_index=True,
                        width="stretch",
                        key=f"qz_editor_{q_cid}_{q_date}_{q_name}_{int(q_total)}",
                    )
                    filled = q_edit.dropna(subset=["맞은 개수"])
                    if len(filled):
                        avg_rate = (filled["맞은 개수"].astype(float) / q_total * 100).mean()
                        st.caption(f"입력 {len(filled)}명 · 평균 정답률 {avg_rate:.0f}%")
                    if st.button(f"💾 {q_cname} 테스트 점수 한 번에 저장", type="primary", key="qz_save"):
                        if not q_name:
                            st.warning("테스트 이름을 입력해 주세요. (예: 관동별곡 어휘 OX)")
                        elif filled.empty:
                            st.warning("맞은 개수를 한 명 이상 입력해 주세요.")
                        elif (filled["맞은 개수"].astype(float) > q_total).any():
                            st.warning(f"맞은 개수가 전체 문항 수({int(q_total)})보다 큰 학생이 있어요.")
                        else:
                            with engine.begin() as conn:
                                conn.execute(text("""
                                    DELETE FROM scores WHERE exam_type = '수업 테스트' AND class_id = :c
                                      AND record_date = :d AND category = :n
                                """), {"c": q_cid, "d": str(q_date), "n": q_name})
                            for _, r in filled.iterrows():
                                insert_score(dict(member_id=int(r["학생ID"]), record_date=str(q_date), category=q_name,
                                                  score=float(r["맞은 개수"]), max_score=float(q_total),
                                                  feedback=sv(r["메모"]).strip(), exam_type="수업 테스트",
                                                  class_id=q_cid, quiz_format=q_fmt))
                            rate = (filled["맞은 개수"].astype(float) / q_total * 100).mean()
                            ss.flash = f"✏️ {q_cname} '{q_name}' {len(filled)}명 저장 · 평균 정답률 {rate:.0f}%"
                            st.rerun()

        else:  # 기타
            with st.form("form_etc"):
                c1, c2 = st.columns([2, 1])
                c1.selectbox(f"학생 선택 ({len(stu_opts)}명)", stu_opts, key="et_stu")
                c2.date_input("시험 일자", today_kst(), key="et_date")
                st.text_input("시험 이름 *", placeholder="시험 이름을 적어 주세요.", key="et_cat")
                st.text_input("범위 (선택)", key="et_scope")
                s1, s2 = st.columns(2)
                s1.number_input("점수 *", min_value=0.0, max_value=1000.0, step=0.5, key="et_score")
                s2.number_input("만점", min_value=1.0, max_value=1000.0, value=100.0, step=1.0, key="et_max")
                st.text_area("메모 / 피드백", key="et_fb", height=80)
                st.form_submit_button("💾 성적 저장", type="primary", on_click=cb_etc)

        if "sc_msg" in ss:
            st.warning(ss.pop("sc_msg"))

        # ---------- 저장된 성적 수정 · 삭제 ----------
        def load_score_rows(where_sql="", params=None, limit=100):
            with engine.connect() as conn:
                df = rq(text(f"""
                    SELECT s.*, m.name AS m_name
                    FROM scores s JOIN members m ON s.member_id = m.id
                    {where_sql}
                    ORDER BY s.record_date DESC, s.id DESC LIMIT {int(limit)}
                """), conn, params=params or {})
            if not df.empty:
                df["exam_type"] = df["exam_type"].fillna("모의고사")
            return df

        def render_score_edit(row, kp):
            """[수정 32] 성적 하나를 고치는 칸 — 위 '수정·삭제' 칸과 아래 표 선택에서 같이 씀"""
            sid = int(row["id"])
            rtype = row["exam_type"]

            def num(v, default=None):
                return default if v is None or pd.isna(v) else float(v)

            with st.form(f"{kp}_sc_edit_form_{sid}"):
                e1, e2 = st.columns([2, 1])
                ed_cat = e1.text_input("시험 이름", value=sv(row["category"]))
                try:
                    cur_d = datetime.strptime(row["record_date"], "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    cur_d = today_kst()
                ed_date = e2.date_input("일자", cur_d)
                if rtype == "모의고사":
                    # [수정 49] 나중에 알게 된 과목 점수를 채워 넣을 수 있게: 모르는 칸은 비워 둠
                    a, b, c, d = st.columns(4)
                    ed_r = a.number_input("독서와 작문", 0.0, 100.0, num(row["reading_score"]), 0.5, placeholder="모름")
                    ed_l = b.number_input("문학", 0.0, 100.0, num(row["literature_score"]), 0.5, placeholder="모름")
                    ed_g = c.number_input("화법과 언어", 0.0, 100.0, num(row["grammar_score"]), 0.5, placeholder="모름")
                    ed_tot_in = d.number_input("총점", 0.0, 100.0, num(row["score"]), 0.5, placeholder="비우면 합계")
                    ed_score, ed_max = None, 100.0
                else:
                    a, b = st.columns(2)
                    ed_score = a.number_input("점수" if rtype != "수업 테스트" else "맞은 개수", 0.0, 1000.0,
                                              num(row["score"], 0.0), 0.5)
                    ed_max = b.number_input("만점" if rtype != "수업 테스트" else "전체 문항 수", 1.0, 1000.0,
                                            num(row["max_score"], 100.0), 1.0)
                g1, g2 = st.columns(2)
                ed_grade = g1.text_input("등급 / 성취도", value=sv(row["grade"]))
                ed_scope = g2.text_input("범위", value=sv(row["exam_scope"]))
                ed_wrong = st.text_input("틀린 문항", value=sv(row["wrong_questions"]))
                ed_fb = st.text_area("피드백 / 메모", value=sv(row["feedback"]), height=70)
                confirm_sc = st.checkbox("이 성적을 삭제합니다 (되돌릴 수 없음)")
                b1, b2 = st.columns(2)
                do_save = b1.form_submit_button("수정 저장", type="primary")
                do_del = b2.form_submit_button("삭제")
            mk_err = ""
            if do_save and rtype == "모의고사":
                if ed_tot_in is not None and not any((ed_r, ed_l, ed_g)):
                    ed_r, ed_l, ed_g = None, None, None
                ed_score, mk_err = mock_total(ed_r, ed_l, ed_g, ed_tot_in)
            if do_save:
                if mk_err:
                    st.warning(mk_err)
                elif ed_score > ed_max:
                    st.warning("점수가 만점보다 커요.")
                else:
                    params = {"cat": ed_cat.strip(), "d": str(ed_date), "sc": ed_score, "mx": ed_max,
                              "gr": ed_grade.strip(), "scope": ed_scope.strip(), "wq": ed_wrong.strip(),
                              "fb": ed_fb.strip(), "id": sid}
                    extra = ""
                    if rtype == "모의고사":
                        extra = ", reading_score = :r, literature_score = :l, grammar_score = :g"
                        params.update({"r": ed_r, "l": ed_l, "g": ed_g})
                    with engine.begin() as conn:
                        conn.execute(text(f"""
                            UPDATE scores SET category = :cat, record_date = :d, score = :sc, max_score = :mx,
                                grade = :gr, exam_scope = :scope, wrong_questions = :wq, feedback = :fb {extra}
                            WHERE id = :id
                        """), params)
                    ss.flash = f"✏️ {row['m_name']} · {ed_cat} 성적을 수정했어요."
                    st.rerun()
            if do_del:
                if not confirm_sc:
                    st.warning("삭제하려면 확인 칸을 먼저 체크해 주세요.")
                else:
                    with engine.begin() as conn:
                        conn.execute(text("DELETE FROM scores WHERE id = :id"), {"id": sid})
                    ss.pop("sc_edit_sel", None)
                    ss.pop("score_recent_tbl", None)
                    ss.flash = "🗑️ 성적을 삭제했어요."
                    st.rerun()

        st.divider()
        with st.expander("✏️/🗑️ 저장된 성적 찾아서 수정·삭제", expanded=False):
            with engine.connect() as conn:
                n_all_sc = conn.execute(text("SELECT COUNT(*) FROM scores")).scalar()
            if not n_all_sc:
                st.info("저장된 성적이 없습니다.")
            else:
                f1, f2 = st.columns([1, 2])
                f_type = f1.selectbox("종류", ["전체"] + EXAM_TYPES, key="sc_edit_type")
                f_kw = f2.text_input("학생 이름 / 시험 이름 검색", key="sc_edit_kw")
                # [수정 55] 종류나 검색어를 정하면 최근 100건이 아니라 전체 기록에서 찾음
                conds, prm = [], {}
                if f_type != "전체":
                    conds.append("COALESCE(s.exam_type, '모의고사') = :tp")
                    prm["tp"] = f_type
                if f_kw.strip():
                    conds.append("(m.name ILIKE :kw OR COALESCE(s.category, '') ILIKE :kw)")
                    prm["kw"] = f"%{f_kw.strip()}%"
                searching = bool(conds)
                sc_edit = load_score_rows(("WHERE " + " AND ".join(conds)) if conds else "", prm,
                                          5000 if searching else 100)
                view = sc_edit
                st.caption(f"찾은 성적 {len(view)}건" if searching else
                           f"최근 {len(view)}건을 보여 줘요. 종류를 고르거나 이름으로 검색하면 지난 기록 전체에서 찾아요.")
                if view.empty:
                    st.caption("조건에 맞는 성적이 없습니다.")
                else:
                    opts = {f"[{r['record_date']}] {EXAM_ICONS.get(r['exam_type'], '')} {r['m_name']} · {sv(r['category'])} "
                            f"({fmt_score(r['score'], r['max_score'])}) · #{r['id']}": int(r["id"]) for _, r in view.iterrows()}
                    sel = st.selectbox("수정/삭제할 성적", list(opts.keys()), key="sc_edit_sel")
                    render_score_edit(sc_edit[sc_edit["id"] == opts[sel]].iloc[0], "panel")

        st.subheader("🕒 최근 입력한 성적")
        with engine.connect() as conn:
            recent_sc = rq("""
                SELECT COALESCE(s.exam_type, '모의고사') AS 종류, s.record_date AS 일자, m.name AS 이름,
                       s.category AS 시험, s.score, s.max_score, COALESCE(s.grade, '') AS 등급,
                       COALESCE(NULLIF(s.exam_scope, ''), s.quiz_format, '') AS "범위·유형",
                       COALESCE(s.wrong_questions, '') AS 오답, s.member_id, s.id
                FROM scores s JOIN members m ON s.member_id = m.id
                ORDER BY s.id DESC LIMIT 15
            """, conn)
        if recent_sc.empty:
            st.caption("아직 입력한 성적이 없습니다.")
        else:
            recent_sc.insert(4, "점수", [fmt_score(a, b) for a, b in zip(recent_sc["score"], recent_sc["max_score"])])
            ev_sc = student_table(recent_sc.drop(columns=["score", "max_score", "member_id", "id"]).fillna(""),
                                  recent_sc["member_id"].tolist(), recent_sc["이름"].tolist(), "score_recent_tbl",
                                  hint="👆 맨 왼쪽 네모 칸을 누르면 바로 아래에서 고칠 수 있고, 학생 페이지로도 갈 수 있어요.")
            # [수정 32] 표에서 고른 성적을 바로 아래에서 수정
            if ev_sc.selection.rows and ev_sc.selection.rows[0] < len(recent_sc):
                pick_id = int(recent_sc.iloc[ev_sc.selection.rows[0]]["id"])
                pick = load_score_rows("WHERE s.id = :id", {"id": pick_id}, 1)
                if not pick.empty:
                    with st.container(border=True):
                        st.markdown(f"**✏️ 이 성적 바로 고치기** · {pick.iloc[0]['m_name']} · {sv(pick.iloc[0]['category'])}")
                        render_score_edit(pick.iloc[0], "inline")

# 4. 상담/소통 일지 [수정 30] — 대상(학생/학부모)·방법·다시 연락할 날
elif menu == MENU_LOG:
    back_link()
    st.header("💬 상담 · 소통 일지")
    ss = st.session_state
    with engine.connect() as conn:
        # [수정 4] 퇴원생은 입력 목록에서 제외
        members = rq(f"""
            SELECT id, name, group_name, contact, parent_contact, parent_relation
            FROM members {ACTIVE_ONLY} ORDER BY name ASC
        """, conn)

    # ---------- 📞 연락할 일 (다시 연락하기로 한 약속) ----------
    pending = load_followups(None)
    if not pending.empty:
        st.subheader(f"📞 연락할 일 {len(pending)}건")
        followup_cards(pending, "lgpage")
        st.divider()

    if members.empty:
        st.warning("먼저 학생을 등록해 주세요.")
    else:
        member_dict = {f"[{sv(row['group_name'], '소속 없음')}] {row['name']} (ID:{row['id']})": int(row['id'])
                       for _, row in members.iterrows()}
        info_by_id = members.set_index("id")
        for k, v in {"lg_topic": "", "lg_details": "", "lg_fu": None, "lg_funote": ""}.items():
            ss.setdefault(k, v)

        def cb_log():
            if not ss.lg_topic.strip():
                ss.lg_msg = "주제를 입력해 주세요. (예: 기말 대비 학습 상황 안내)"
                return
            mid = member_dict[ss.log_add_target]
            with engine.begin() as conn:
                conn.execute(text("""
                    INSERT INTO logs (member_id, log_date, topic, details, target, method,
                                      followup_date, followup_note, followup_done)
                    VALUES (:m, :d, :tp, :dt, :tg, :mt, :fu, :fn, FALSE)
                """), {"m": mid, "d": str(ss.lg_date), "tp": ss.lg_topic.strip(), "dt": ss.lg_details.strip(),
                       "tg": ss.lg_who, "mt": ss.lg_how, "fu": str(ss.lg_fu) if ss.lg_fu else None,
                       "fn": ss.lg_funote.strip()})
            name = ss.log_add_target.split("] ")[-1].split(" (ID")[0]
            ss.flash = f"💬 {name} 상담 일지를 저장했어요." + (f" 📞 {ss.lg_fu.month}/{ss.lg_fu.day} 다시 연락 예정" if ss.lg_fu else "")
            # 대상·방법·날짜는 남기고 내용만 비움
            for k, v in {"lg_topic": "", "lg_details": "", "lg_fu": None, "lg_funote": ""}.items():
                ss[k] = v

        col_lg_add, col_lg_edit = st.columns([1.2, 1])

        with col_lg_add:
            with st.expander("➕ 새 상담 일지 작성", expanded=True):
                # 학생 선택은 양식 밖에: 고르자마자 연락처가 보이도록
                tgt_label = st.selectbox("학생 선택", list(member_dict.keys()), key="log_add_target")
                mi = info_by_id.loc[member_dict[tgt_label]]
                rel = sv(mi["parent_relation"])
                st.caption(f"📞 학생 {sv(mi['contact'], '-')}　·　👪 학부모{(' (' + rel + ')') if rel else ''} "
                           f"{sv(mi['parent_contact'], '-')}")
                with st.form("log_form"):
                    c1, c2, c3 = st.columns([1, 1.3, 1])
                    c1.date_input("상담 일자", today_kst(), key="lg_date")
                    c2.radio("대상", LOG_TARGETS, horizontal=True, key="lg_who")
                    c3.selectbox("방법", LOG_METHODS, key="lg_how")
                    st.text_input("주제 *", placeholder="상담 주제를 짧게 적어 주세요.", key="lg_topic")
                    st.text_area("상세 내용 및 다음 점검 과제", key="lg_details", height=110)
                    f1, f2 = st.columns([1, 2])
                    f1.date_input("다시 연락할 날 (선택)", key="lg_fu",
                                  help="정하면 그날 '오늘' 화면의 '연락할 일'에 떠요.")
                    f2.text_input("다시 연락할 내용", placeholder="다시 연락할 때 할 이야기", key="lg_funote")
                    st.form_submit_button("💾 일지 저장", type="primary", on_click=cb_log)
                if "lg_msg" in ss:
                    st.warning(ss.pop("lg_msg"))

        def load_log_rows(where_sql="", params=None, limit=100):
            with engine.connect() as conn:
                return rq(text(f"""
                    SELECT l.id, l.log_date, l.topic, l.details, l.target, l.method,
                           l.followup_date, l.followup_note, l.followup_done, m.name, m.group_name
                    FROM logs l JOIN members m ON l.member_id = m.id
                    {where_sql}
                    ORDER BY l.log_date DESC, l.id DESC LIMIT {int(limit)}
                """), conn, params=params or {})

        def render_log_edit(target_lg, kp):
            """[수정 32] 상담 기록 하나를 고치는 칸 — 위 '수정·삭제' 칸과 아래 표 선택에서 같이 씀"""
            lid = int(target_lg["id"])
            with st.form(f"{kp}_log_edit_form_{lid}"):
                try:
                    curr_lg_dt = datetime.strptime(target_lg['log_date'], "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    curr_lg_dt = today_kst()
                try:
                    curr_fu = datetime.strptime(sv(target_lg['followup_date']), "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    curr_fu = None
                cur_who = sv(target_lg["target"])
                cur_how = sv(target_lg["method"])
                e1, e2, e3 = st.columns([1, 1.3, 1])
                ed_log_date = e1.date_input("상담 일자", curr_lg_dt)
                ed_who = e2.radio("대상", LOG_TARGETS, horizontal=True,
                                  index=LOG_TARGETS.index(cur_who) if cur_who in LOG_TARGETS else 0)
                if not cur_who:
                    e2.caption("예전 기록이라 대상이 비어 있었어요. 맞게 고르고 저장해 주세요.")
                ed_how = e3.selectbox("방법", LOG_METHODS,
                                      index=LOG_METHODS.index(cur_how) if cur_how in LOG_METHODS else 0)
                ed_topic = st.text_input("상담 주제", value=sv(target_lg['topic']))
                ed_details = st.text_area("상세 내용", value=sv(target_lg['details']))
                g1, g2 = st.columns([1, 2])
                ed_fu = g1.date_input("다시 연락할 날", value=curr_fu)
                ed_funote = g2.text_input("다시 연락할 내용", value=sv(target_lg['followup_note']))
                done_val = target_lg["followup_done"]
                ed_done = st.checkbox("다시 연락 완료", value=bool(done_val) if not pd.isna(done_val) else False)

                # [수정 6] 삭제는 체크해야만 실행
                confirm_lg_del = st.checkbox("이 상담 일지를 삭제합니다 (되돌릴 수 없음)")

                btn_l1, btn_l2 = st.columns(2)
                save_lg = btn_l1.form_submit_button("수정 저장", type="primary")
                del_lg = btn_l2.form_submit_button("일지 삭제")

            if save_lg:
                if not ed_topic.strip():
                    st.warning("주제는 비워 둘 수 없어요.")
                else:
                    with engine.begin() as conn:
                        conn.execute(text("""
                            UPDATE logs SET log_date = :dt, topic = :tp, details = :dtl, target = :tg, method = :mt,
                                followup_date = :fu, followup_note = :fn, followup_done = :fd
                            WHERE id = :id
                        """), {"dt": str(ed_log_date), "tp": ed_topic.strip(), "dtl": ed_details, "tg": ed_who,
                               "mt": ed_how, "fu": str(ed_fu) if ed_fu else None, "fn": ed_funote.strip(),
                               "fd": bool(ed_done), "id": lid})
                    ss.flash = f"✏️ {target_lg['name']} 상담 일지를 수정했어요."
                    st.rerun()
            if del_lg:
                if not confirm_lg_del:
                    st.warning("삭제하려면 위의 확인 칸을 먼저 체크해 주세요.")
                else:
                    with engine.begin() as conn:
                        conn.execute(text("DELETE FROM logs WHERE id = :id"), {"id": lid})
                    ss.pop("lg_edit_sel", None)
                    ss.pop("log_recent_tbl", None)
                    ss.flash = "🗑️ 상담 일지를 삭제했어요."
                    st.rerun()

        with col_lg_edit:
            with st.expander("✏️/🗑️ 상담 기록 찾아서 수정·삭제", expanded=False):
                with engine.connect() as conn:
                    n_all_lg = conn.execute(text("SELECT COUNT(*) FROM logs")).scalar()
                if not n_all_lg:
                    st.info("수정할 상담 일지가 없습니다.")
                else:
                    lg_kw = st.text_input("학생 이름 / 주제 검색", key="lg_edit_kw")
                    # [수정 55] 검색하면 최근 100건이 아니라 전체에서 찾음
                    if lg_kw.strip():
                        logs_for_edit = load_log_rows("WHERE m.name ILIKE :kw OR COALESCE(l.topic, '') ILIKE :kw",
                                                      {"kw": f"%{lg_kw.strip()}%"}, 5000)
                        st.caption(f"찾은 기록 {len(logs_for_edit)}건")
                    else:
                        logs_for_edit = load_log_rows()
                        st.caption(f"최근 {len(logs_for_edit)}건을 보여 줘요. 이름이나 주제로 검색하면 지난 기록 전체에서 찾아요.")
                    view_lg = logs_for_edit
                    if view_lg.empty:
                        st.caption("조건에 맞는 기록이 없어요.")
                    else:
                        log_options = {
                            f"[{row['log_date']}] {row['name']} - {sv(row['topic'])} (ID:{row['id']})": int(row['id'])
                            for _, row in view_lg.iterrows()
                        }
                        selected_lg_label = st.selectbox("수정/삭제할 일지 선택", list(log_options.keys()), key="lg_edit_sel")
                        render_log_edit(logs_for_edit[logs_for_edit['id'] == log_options[selected_lg_label]].iloc[0], "panel")

        st.divider()
        st.subheader("🕒 최근 상담 기록")
        with engine.connect() as conn:
            recent_lg = rq("""
                SELECT l.log_date AS 상담일자, m.name AS 이름, COALESCE(NULLIF(l.target, ''), '미분류') AS 대상,
                       COALESCE(l.method, '') AS 방법, l.topic AS 주제,
                       CASE WHEN l.followup_date IS NULL THEN ''
                            WHEN l.followup_done THEN '✅ ' || substr(l.followup_date, 6)
                            ELSE '📞 ' || substr(l.followup_date, 6) END AS "다시 연락",
                       l.details AS 상세내용, l.member_id, l.id
                FROM logs l
                JOIN members m ON l.member_id = m.id
                ORDER BY l.log_date DESC, l.id DESC LIMIT 15
            """, conn)
        if not recent_lg.empty:
            ev_lg = student_table(recent_lg.drop(columns=["member_id", "id"]).fillna(""), recent_lg["member_id"].tolist(),
                                  recent_lg["이름"].tolist(), "log_recent_tbl",
                                  hint="👆 맨 왼쪽 네모 칸을 누르면 바로 아래에서 고칠 수 있고, 학생 페이지로도 갈 수 있어요.")
            # [수정 32] 표에서 고른 기록을 바로 아래에서 수정
            if ev_lg.selection.rows and ev_lg.selection.rows[0] < len(recent_lg):
                pick_id = int(recent_lg.iloc[ev_lg.selection.rows[0]]["id"])
                pick = load_log_rows("WHERE l.id = :id", {"id": pick_id}, 1)
                if not pick.empty:
                    with st.container(border=True):
                        st.markdown(f"**✏️ 이 기록 바로 고치기** · {pick.iloc[0]['name']} · {sv(pick.iloc[0]['topic'])}")
                        render_log_edit(pick.iloc[0], "inline")
        else:
            st.caption("아직 상담 기록이 없어요.")

# 5. 개인별 종합 조회 (퇴원생 기록도 볼 수 있도록 전체 학생 대상)
elif menu == MENU_PORTFOLIO:
    st.header("5. 국어 학습 종합 포트폴리오")
    with engine.connect() as conn:
        members = rq("SELECT id, name, group_name, status FROM members ORDER BY name ASC", conn)

    if members.empty:
        st.warning("등록된 학생이 없습니다.")
    else:
        # [수정 29] 사이드바로 다시 들어오면 마지막으로 보던 학생을 그대로 보여 줌
        if "pf_target_id" not in st.session_state and "pf_student_select" not in st.session_state \
                and "pf_last_id" in st.session_state:
            st.session_state["pf_target_id"] = st.session_state["pf_last_id"]
        # [수정 23] 다른 화면에서 학생을 눌러 넘어왔으면, 필터를 풀고 그 학생을 선택
        if "pf_target_id" in st.session_state:
            tid = st.session_state.pop("pf_target_id")
            hit = members[members["id"] == tid]
            if not hit.empty:
                hr = hit.iloc[0]
                st.session_state["pf_group_filter"] = "전체 학교"
                st.session_state["pf_name_search"] = ""
                st.session_state["pf_student_select"] = (f"[{sv(hr['group_name'], '소속 없음')}] {hr['name']} (ID:{hr['id']})"
                                                         + (" · 퇴원" if hr['status'] == '퇴원' else ""))
        f_c1, f_c2 = st.columns([1, 2])
        all_grps_portfolio = ["전체 학교"] + sorted([g for g in members['group_name'].dropna().unique() if g])
        chosen_grp = f_c1.selectbox("🏫 학교/그룹별 필터", all_grps_portfolio, key="pf_group_filter")
        search_kw_pf = f_c2.text_input("🔍 학생 이름 검색", placeholder="조회할 학생 이름을 입력하세요", key="pf_name_search")

        filtered_members = members.copy()
        if chosen_grp != "전체 학교":
            filtered_members = filtered_members[filtered_members['group_name'] == chosen_grp]
        if search_kw_pf.strip():
            filtered_members = filtered_members[filtered_members['name'].str.contains(search_kw_pf.strip(), na=False)]

        if filtered_members.empty:
            st.warning("검색 조건과 일치하는 학생이 없습니다.")
        else:
            member_dict = {
                f"[{sv(row['group_name'], '소속 없음')}] {row['name']} (ID:{row['id']})" + (" · 퇴원" if row['status'] == '퇴원' else ""): row['id']
                for _, row in filtered_members.iterrows()
            }
            selected_label = st.selectbox("조회할 학생 선택", list(member_dict.keys()), key="pf_student_select")
            selected_id = member_dict[selected_label]
            st.session_state["pf_last_id"] = int(selected_id)

            with engine.connect() as conn:
                m_info = rq(text("SELECT * FROM members WHERE id = :id"), conn, params={"id": selected_id}).iloc[0]
                st.markdown(f"### 👤 {m_info['name']} 학생 ({sv(m_info['group_name'], '소속 없음')})")
                my_classes = rq(text("""
                    SELECT c.id, c.name FROM class_members cm JOIN classes c ON c.id = cm.class_id
                    WHERE cm.member_id = :id ORDER BY c.name
                """), conn, params={"id": selected_id})
                my_sched = rq(text("""
                    SELECT s.class_id, s.weekday, s.start_time, s.end_time FROM class_schedules s
                    JOIN class_members cm ON cm.class_id = s.class_id
                    WHERE cm.member_id = :id ORDER BY s.weekday, s.start_time
                """), conn, params={"id": selected_id})
                # [수정 30] 학생·학부모 연락처와 마지막 학부모 연락
                last_parent = conn.execute(text("""
                    SELECT MAX(log_date) FROM logs WHERE member_id = :id AND target IN ('학부모', '둘 다')
                """), {"id": selected_id}).scalar()
                rel_ = sv(m_info.get("parent_relation"))
                st.write(f"📞 학생 {sv(m_info['contact'], '-')}　|　👪 학부모{(' (' + rel_ + ')') if rel_ else ''} "
                         f"{sv(m_info.get('parent_contact'), '-')}")
                if sv(m_info["notes"]).strip():   # [수정 52] 메모는 줄바꿈을 살려 따로
                    st.markdown("📝 " + md(sv(m_info["notes"]).strip()).replace("\n", "  \n"))
                if last_parent:
                    gap_ = (today_kst() - datetime.strptime(last_parent, "%Y-%m-%d").date()).days
                    st.caption(f"마지막 학부모 연락: {last_parent[5:].replace('-', '/')} ({gap_}일 전)"
                               + ("　⚠️ 한 달이 넘었어요" if gap_ > 30 else ""))
                else:
                    st.caption("학부모 연락 기록이 아직 없어요.")
                # [수정 28] 이 학생으로 바로 할 일 (학생이 미리 선택된 입력 화면으로)
                if sv(m_info["status"], "재원") != "퇴원":
                    stu_label = f"[{sv(m_info['group_name'], '소속 없음')}] {m_info['name']} (ID:{m_info['id']})"
                    q1, q2, _q = st.columns([1, 1, 2])
                    q1.button("✏️ 상담 기록하기", key="pf_go_log", on_click=go_log_for, args=(stu_label, int(selected_id), m_info["name"]), width="stretch")
                    q2.button("📝 시험 기록하기", key="pf_go_score", on_click=go_score_for, args=(stu_label, int(selected_id), m_info["name"]), width="stretch")
                else:
                    st.caption("퇴원한 학생이에요. 다시 수업을 들으면 '구성원 등록/목록'에서 재원으로 복원해 주세요.")
                if my_classes.empty:
                    st.write("🏫 수강 반: 배정된 반 없음")
                else:
                    st.write(md("🏫 수강 반: " + " / ".join(
                        f"{r.name} ({schedule_text(my_sched[my_sched['class_id'] == r.id]) or '시간 미등록'})"
                        for r in my_classes.itertuples())))
                    # [수정 26] 같은 반 학생에게 바로 이동
                    mates = rq(text("""
                        SELECT cm.class_id, m.id, m.name FROM class_members cm JOIN members m ON m.id = cm.member_id
                        WHERE cm.class_id IN (SELECT class_id FROM class_members WHERE member_id = :id)
                          AND m.id <> :id AND (m.status = '재원' OR m.status IS NULL)
                        ORDER BY m.name
                    """), conn, params={"id": selected_id})
                    pop_cols = st.columns(max(len(my_classes), 1) + 2)
                    for j, r in enumerate(my_classes.itertuples()):
                        cm_ = mates[mates["class_id"] == r.id]
                        with pop_cols[j].popover(f"👥 {r.name} ({len(cm_) + 1}명)", width="stretch"):
                            st.button(f"🏫 {r.name} 반 페이지 →", key=f"pf_cls_{r.id}", on_click=go_class,
                                      args=(r.id,), type="primary", width="stretch")
                            if cm_.empty:
                                st.caption("같은 반 다른 학생이 없어요.")
                            for mm in cm_.itertuples():
                                st.button(f"👤 {mm.name}", key=f"mate_{r.id}_{mm.id}", on_click=go_student,
                                          args=(mm.id,), width="stretch")
                st.divider()

                # [수정 56] 이 학생의 할 일 (개별 보강 · 재시험 · 과제 재제출)
                stu_tasks = load_tasks("WHERE t.member_id = :m", {"m": int(selected_id)})
                open_t = stu_tasks[~stu_tasks["done"].astype(bool)]
                done_t = stu_tasks[stu_tasks["done"].astype(bool)].sort_values("done_date", ascending=False)
                st.subheader(f"📌 할 일 {len(open_t)}건" if len(open_t) else "📌 할 일")
                mk_done = done_t[done_t["kind"] == "개별 보강"]
                if len(mk_done):   # [수정 57] 보강을 어떤 방식으로 했는지 모아 보기
                    mk_real = mk_done[mk_done["method"] != MK_SKIP]
                    n_skip = int((mk_done["method"] == MK_SKIP).sum())
                    parts_ = [f"{w} {int((mk_real['method'] == w).sum())}" for w in MK_METHODS[:-1] if (mk_real["method"] == w).sum()]
                    bits_ = []
                    if len(mk_real):
                        bits_.append(f"개별 보강 {len(mk_real)}회" + (f" ({' · '.join(parts_)})" if parts_ else ""))
                    if n_skip:
                        bits_.append(f"보강 안 함 {n_skip}회")
                    st.caption("지금까지 결석 뒤 " + " · ".join(bits_))
                if open_t.empty:
                    st.caption("남은 할 일이 없어요.")
                else:
                    task_cards(open_t, "pf", show_student=False)
                ta1, ta2 = st.columns(2)
                with ta1.expander("➕ 할 일 추가 (개별 보강 · 재시험 · 과제 재제출)"):
                    absences = rq(text("""
                        SELECT a.event_date, a.class_id, COALESCE(c.name, '') AS cname FROM attendance a
                        LEFT JOIN classes c ON c.id = a.class_id
                        WHERE a.member_id = :m AND a.status = '결석' ORDER BY a.event_date DESC LIMIT 20
                    """), conn, params={"m": int(selected_id)})
                    ab_opts = {"(결석한 날과 연결하지 않음)": (None, None)}
                    for ab in absences.itertuples():
                        ab_opts[f"{_d_label(ab.event_date)} {ab.cname} 결석"] = (ab.event_date, ab.class_id)
                    with st.form(f"task_add_{selected_id}"):
                        y1, y2, y3 = st.columns(3)
                        nk = y1.selectbox("종류", TASK_KINDS)
                        nw = st.radio("보강 방식 (개별 보강일 때)", MK_METHODS, horizontal=True)
                        nd_ = y2.date_input("날짜", value=today_kst() + timedelta(days=1))
                        nt_ = y3.time_input("시간 (선택)", value=None, step=300)
                        nab = st.selectbox("결석한 날 (개별 보강일 때)", list(ab_opts.keys()),
                                           help="고르면 보강 완료 때 그날 출결이 '보강완료'로 바뀌어요.")
                        nm_ = st.text_input("메모", placeholder="예: 관동별곡 어휘 OX 재시험, 교재 p.45~52 다시 풀기")
                        if st.form_submit_button("📌 할 일 저장", type="primary"):
                            o_d, o_c = ab_opts[nab] if nk == "개별 보강" else (None, None)
                            skip_ = nk == "개별 보강" and nw == MK_SKIP   # [수정 64] 보강 안 함은 바로 완료
                            with engine.begin() as conn2:
                                conn2.execute(text("""
                                    INSERT INTO student_tasks (member_id, kind, method, due_date, start_time, memo, class_id,
                                                               origin_date, done, done_date)
                                    VALUES (:m, :k, :w, :d, :t, :mm, :c, :o, :dn, :dd)
                                """), {"m": int(selected_id), "k": nk, "w": nw if nk == "개별 보강" else "",
                                       "d": str(today_kst()) if skip_ else str(nd_),
                                       "t": None if skip_ else (nt_.strftime("%H:%M") if nt_ else None), "mm": nm_.strip(),
                                       "c": int(o_c) if o_c is not None and not pd.isna(o_c) else None, "o": o_d,
                                       "dn": skip_, "dd": str(today_kst()) if skip_ else None})
                            st.session_state["flash"] = (f"⏭️ {m_info['name']} 보강 안 함으로 정리했어요." if skip_ else
                                                         f"📌 {m_info['name']} {josa(nk, '을', '를')} "
                                                         f"{josa(f'{nd_.month}/{nd_.day}({WEEKDAYS[nd_.weekday()]})', '으로', '로')} 잡았어요.")
                            st.rerun()
                with ta2.expander(f"✅ 완료한 할 일 {len(done_t)}건"):
                    if done_t.empty:
                        st.caption("아직 완료한 할 일이 없어요.")
                    for r in done_t.head(15).itertuples():
                        z1, z2 = st.columns([3, 1])
                        z1.markdown(md(f"{task_title(r.kind, r.method)} · {_d_label(r.due_date)}"
                                       + (f" · {sv(r.memo)}" if sv(r.memo) else "")
                                       + (f" · 완료 {_d_label(r.done_date)}" if sv(r.done_date) else "")))
                        z2.button("↩️ 되돌리기", key=f"pf_tundo_{r.id}", on_click=task_undo, args=(r.id,), width="stretch")
                st.divider()

                col_att, col_score = st.columns([1, 1.4])

                with col_att:
                    st.subheader("📅 출결 · 과제")
                    df_att = rq(text("""
                        SELECT a.event_date AS 일자, COALESCE(c.name, '') AS 반, a.status AS 상태,
                               COALESCE(a.homework_status, '') AS 과제
                        FROM attendance a LEFT JOIN classes c ON c.id = a.class_id
                        WHERE a.member_id = :id ORDER BY a.event_date DESC
                    """), conn, params={"id": selected_id})
                    if df_att.empty:
                        st.caption("출결 기록이 없습니다.")
                    else:
                        # [수정 25] 출석률, 과제 완료율
                        n_all = len(df_att)
                        n_ok = int(df_att["상태"].isin(["출석", "보강완료"]).sum())
                        hw_rows = df_att[df_att["과제"].isin(HW_CHECKED)]
                        m1, m2 = st.columns(2)
                        m1.metric("출석률", f"{n_ok / n_all * 100:.0f}%", help=f"출석·보강완료 {n_ok} / 전체 {n_all}회")
                        if len(hw_rows):
                            n_done = int((hw_rows["과제"] == "완료").sum())
                            m2.metric("과제 완료율", f"{n_done / len(hw_rows) * 100:.0f}%",
                                      help=f"완료 {n_done} / 검사 {len(hw_rows)}회 ({hw_summary(hw_rows)})")
                        else:
                            m2.metric("과제 완료율", "-", help="아직 과제 검사 기록이 없어요")
                        st.dataframe(df_att, hide_index=True, width="stretch")

                # [수정 21] 시험 종류별로 그래프를 나눠서
                df_sc_all = rq(text("""
                    SELECT record_date, COALESCE(exam_type, '모의고사') AS exam_type, category, score, max_score,
                           grade, exam_scope, quiz_format, reading_score, literature_score, grammar_score,
                           wrong_questions, feedback, school_avg
                    FROM scores WHERE member_id = :id ORDER BY record_date ASC, id ASC
                """), conn, params={"id": selected_id})
                with col_score:
                    st.subheader("📈 성적 추이")
                    if df_sc_all.empty:
                        st.info("등록된 성적 데이터가 없습니다.")
                    else:
                        present = [t for t in EXAM_TYPES if t in set(df_sc_all["exam_type"])]
                        for t, tab in zip(present, st.tabs([f"{EXAM_ICONS[t]} {t}" for t in present])):
                            with tab:
                                d = df_sc_all[df_sc_all["exam_type"] == t].copy()
                                d["회차"] = d["record_date"] + " " + d["category"].fillna("")
                                d["mx"] = d["max_score"].fillna(100).astype(float)
                                if t == "모의고사":
                                    d["총점"] = d["score"].astype(float)
                                    trend_chart(d, ["총점"], "총점", 100)
                                elif t == "수업 테스트":
                                    d["정답률(%)"] = (d["score"].astype(float) / d["mx"] * 100).round(0)
                                    trend_chart(d, ["정답률(%)"], "정답률(%)", 100)
                                    st.caption(f"수업 테스트 {len(d)}회 · 평균 정답률 {d['정답률(%)'].mean():.0f}%")
                                else:
                                    d["내 점수"] = (d["score"].astype(float) / d["mx"] * 100).round(1)
                                    cols_plot = ["내 점수"]
                                    if t == "학교 내신" and d["school_avg"].notna().any():
                                        d["학교 평균"] = (d["school_avg"].astype(float) / d["mx"] * 100).round(1)
                                        cols_plot.append("학교 평균")
                                    trend_chart(d, cols_plot, "점수(100점 환산)", 100)
                                if len(d) == 1:
                                    st.caption("기록이 2개 이상 쌓이면 추이가 선으로 이어져요.")

                st.subheader("📊 성적 상세 기록")
                if not df_sc_all.empty:
                    det = df_sc_all.sort_values("record_date", ascending=False).copy()
                    det_view = pd.DataFrame({
                        "종류": det["exam_type"],
                        "일자": det["record_date"],
                        "시험": det["category"],
                        "점수": [fmt_score(a, b) for a, b in zip(det["score"], det["max_score"])],
                        "등급": det["grade"],
                        "범위·유형": det["exam_scope"].where(det["exam_scope"].fillna("") != "", det["quiz_format"]),
                        "독서와 작문": det["reading_score"],
                        "문학": det["literature_score"],
                        "화법과 언어": det["grammar_score"],
                        "틀린 문항": det["wrong_questions"],
                        "피드백": det["feedback"],
                    })
                    for col in ["독서와 작문", "문학", "화법과 언어"]:
                        det_view[col] = [(("-" if t_ == "모의고사" else "") if v is None or pd.isna(v) else f"{float(v):g}")
                                         for v, t_ in zip(det_view[col], det_view["종류"])]
                    st.dataframe(det_view.fillna("").astype(str), hide_index=True, width="stretch")
                else:
                    st.caption("등록된 성적이 없습니다.")

                st.divider()
                st.subheader("💬 상담 이력")
                df_lg = rq(text("""
                    SELECT log_date AS 일자, COALESCE(NULLIF(target, ''), '미분류') AS 대상, COALESCE(method, '') AS 방법,
                           topic AS 주제, details AS 상세내용,
                           CASE WHEN followup_date IS NULL OR followup_date = '' THEN ''
                                WHEN followup_done THEN '✅ ' || substr(followup_date, 6)
                                ELSE '📞 ' || substr(followup_date, 6) || ' ' || COALESCE(followup_note, '') END AS "다시 연락"
                    FROM logs WHERE member_id = :id ORDER BY log_date DESC, id DESC
                """), conn, params={"id": selected_id})
                if df_lg.empty:
                    st.caption("상담 기록이 없습니다.")
                else:
                    st.dataframe(df_lg.fillna(""), hide_index=True, width="stretch")

# 7. 내 시간표 [수정 15]
elif menu == MENU_TIMETABLE:
    back_link()
    st.header("🗓️ 내 시간표")
    t0 = today_kst()
    with engine.connect() as conn:
        # [수정 20] 반별 학생 이름 (마우스를 올리면 보여 줄 목록)
        tt_names = rq("""
            SELECT cm.class_id, m.name, m.group_name
            FROM class_members cm JOIN members m ON m.id = cm.member_id
            WHERE m.status = '재원' OR m.status IS NULL
            ORDER BY m.name
        """, conn)
        tt_cls = rq("SELECT id, name FROM classes WHERE active ORDER BY name", conn)
        tt_sched = rq("SELECT class_id, weekday, start_time, end_time FROM class_schedules", conn)
    names_map = {cid: list(g["name"]) for cid, g in tt_names.groupby("class_id")}

    def minutes(hhmm):
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)

    # ---------- [수정 27] 보강·휴강 잡기 ----------
    with st.expander("🔁 보강 · 휴강 일정 잡기 / 관리", expanded=bool(st.session_state.pop("ev_open", False))):
        if tt_cls.empty:
            st.caption("먼저 '반·시간표 관리'에서 반을 만들어 주세요.")
        else:
            ev_opts = {r["name"]: int(r["id"]) for _, r in tt_cls.iterrows()}
            e1, e2, e3 = st.columns([2, 1.2, 1])
            ev_cname = e1.selectbox("반", list(ev_opts.keys()), key="ev_cls")
            ev_kind = e2.radio("종류", ["보강", "휴강"], horizontal=True, key="ev_kind",
                               help="보강: 정규 시간 외에 수업을 더 함 / 휴강: 그날 정규 수업을 쉼")
            ev_date = e3.date_input("날짜", t0 + timedelta(days=1), key="ev_date")
            ev_cid = ev_opts[ev_cname]
            reg_day = tt_sched[(tt_sched["class_id"] == ev_cid) & (tt_sched["weekday"] == ev_date.weekday())]
            ev_label = f"{ev_date.month}/{ev_date.day}({WEEKDAYS[ev_date.weekday()]})"

            if ev_kind == "보강":
                s1, s2 = st.columns(2)
                ev_s = s1.time_input("시작", dtime(17, 30), step=300, key="ev_start")
                ev_e = s2.time_input("종료", dtime(19, 0), step=300, key="ev_end")
                ev_memo = st.text_input("메모 (선택)", placeholder="보강 이유 등 (선택)", key="ev_memo_mk")
            else:
                if reg_day.empty:
                    st.warning(f"{ev_label}에는 이 반의 정규 수업이 없어요. 날짜를 확인해 주세요.")
                else:
                    st.caption(md(f"{ev_label} 정규 수업: " + ", ".join(f"{r.start_time}~{r.end_time}" for r in reg_day.itertuples())
                                  + " → 이 수업을 쉬는 것으로 표시돼요."))
                ev_memo = st.text_input("메모 (선택)", placeholder="휴강 이유 등 (선택)", key="ev_memo_cx")

            if st.button(f"💾 {ev_cname} {ev_label} {ev_kind} 저장", type="primary", key="ev_save"):
                ds = str(ev_date)
                with engine.connect() as conn:
                    same = rq(text(
                        "SELECT start_time FROM class_events WHERE class_id = :c AND event_date = :d AND kind = :k"
                    ), conn, params={"c": ev_cid, "d": ds, "k": ev_kind})
                if ev_kind == "보강":
                    s_str, e_str = ev_s.strftime("%H:%M"), ev_e.strftime("%H:%M")
                    day_sess = load_sessions(ev_date, ev_date)
                    day_sess = day_sess[~day_sess["canceled"].astype(bool)] if not day_sess.empty else day_sess
                    clash = day_sess[(day_sess["start_time"] < e_str) & (day_sess["end_time"] > s_str)] if not day_sess.empty else day_sess
                    if e_str <= s_str:
                        st.warning("종료 시각이 시작 시각보다 늦어야 해요. (오후 7시는 19:00)")
                    elif not clash.empty:
                        st.warning("같은 시간에 다른 수업이 있어요: " + ", ".join(
                            f"{c.start_time}~{c.end_time} {c.name}" for c in clash.itertuples()))
                    elif s_str in set(same["start_time"]):
                        st.warning("이미 같은 보강이 저장돼 있어요.")
                    else:
                        with engine.begin() as conn:
                            conn.execute(text("""
                                INSERT INTO class_events (class_id, event_date, kind, start_time, end_time, memo)
                                VALUES (:c, :d, '보강', :s, :e, :m)
                            """), {"c": ev_cid, "d": ds, "s": s_str, "e": e_str, "m": ev_memo.strip()})
                        st.session_state["flash"] = f"🔁 {ev_cname} {ev_label} {s_str} 보강을 잡았어요."
                        st.rerun()
                else:
                    if reg_day.empty:
                        st.warning(f"{ev_label}에는 이 반의 정규 수업이 없어서 휴강으로 잡을 수 없어요.")
                    elif not same.empty:
                        st.warning("이미 휴강으로 잡혀 있어요.")
                    else:
                        with engine.begin() as conn:
                            conn.execute(text("""
                                INSERT INTO class_events (class_id, event_date, kind, start_time, end_time, memo)
                                VALUES (:c, :d, '휴강', NULL, NULL, :m)
                            """), {"c": ev_cid, "d": ds, "m": ev_memo.strip()})
                        st.session_state["flash"] = f"🚫 {ev_cname} {ev_label} 휴강으로 표시했어요."
                        st.rerun()

            # [수정 51] 지난 일주일 것도 보여서 잘못 잡은 일정을 고칠 수 있게
            st.markdown("**최근 · 다가오는 보강 · 휴강**")
            with engine.connect() as conn:
                ev_list = rq(text("""
                    SELECT e.id, e.class_id, e.event_date, e.kind, c.name, e.start_time, e.end_time, e.memo,
                           EXISTS (SELECT 1 FROM attendance a WHERE a.class_id = e.class_id
                                   AND a.event_date = e.event_date) AS done
                    FROM class_events e JOIN classes c ON c.id = e.class_id
                    WHERE e.event_date >= :t ORDER BY e.event_date, e.start_time
                """), conn, params={"t": str(t0 - timedelta(days=7))})
            if ev_list.empty:
                st.caption("잡혀 있는 보강·휴강이 없어요.")
            else:
                def _dlabel(x):
                    d_ = datetime.strptime(x, "%Y-%m-%d").date()
                    return f"{d_.month}/{d_.day}({WEEKDAYS[d_.weekday()]})"

                def _state(k, d, done):
                    if k == "휴강":
                        return "-"
                    if bool(done):
                        return "✅ 완료"
                    return "⚠️ 기록 없음" if d < str(t0) else "예정"
                ev_view = pd.DataFrame({
                    "날짜": [_dlabel(x) for x in ev_list["event_date"]],
                    "종류": ["🔁 보강" if k == "보강" else "🚫 휴강" for k in ev_list["kind"]],
                    "반": ev_list["name"],
                    "시간": [f"{sv(a)}~{sv(b)}" if sv(a) else "정규 시간" for a, b in zip(ev_list["start_time"], ev_list["end_time"])],
                    "상태": [_state(k, d, dn) for k, d, dn in zip(ev_list["kind"], ev_list["event_date"], ev_list["done"])],
                    "메모": ev_list["memo"].fillna(""),
                })
                st.caption("👆 고치거나 취소하려면 맨 왼쪽 네모 칸을 누르세요. 보강은 그날 출결을 기록하면 '✅ 완료'가 돼요.")
                ev_pick = st.dataframe(ev_view, hide_index=True, width="stretch",
                                       on_select="rerun", selection_mode="single-row", key="ev_tbl")
                if ev_pick.selection.rows and ev_pick.selection.rows[0] < len(ev_list):
                    er = ev_list.iloc[ev_pick.selection.rows[0]]
                    eid, ekind, ecid = int(er["id"]), er["kind"], int(er["class_id"])
                    cur_d = datetime.strptime(er["event_date"], "%Y-%m-%d").date()

                    def _t(x, dflt):
                        try:
                            return datetime.strptime(sv(x), "%H:%M").time()
                        except ValueError:
                            return dflt
                    with st.container(border=True):
                        st.markdown(f"**✏️ {_dlabel(er['event_date'])} {er['name']} {ekind} 고치기 · 취소**")
                        if bool(er["done"]):
                            st.caption("이미 출결을 기록한 보강이에요. 일정을 고치거나 지워도 출결 기록은 그대로 남아요.")
                        with st.form(f"ev_edit_form_{eid}"):
                            f1, f2, f3 = st.columns([1.2, 1, 1])
                            nd = f1.date_input("날짜", cur_d)
                            if ekind == "보강":
                                ns = f2.time_input("시작", _t(er["start_time"], dtime(17, 30)), step=300)
                                ne = f3.time_input("종료", _t(er["end_time"], dtime(19, 0)), step=300)
                            nm = st.text_input("메모", value=sv(er["memo"]))
                            g1, g2 = st.columns(2)
                            do_upd = g1.form_submit_button("💾 고친 내용 저장", type="primary")
                            do_cxl = g2.form_submit_button(f"🗑️ 이 {ekind} 취소 (일정 지우기)")
                        if do_cxl:
                            with engine.begin() as conn:
                                conn.execute(text("DELETE FROM class_events WHERE id = :id"), {"id": eid})
                            st.session_state.pop("ev_tbl", None)
                            st.session_state["ev_open"] = True
                            st.session_state["flash"] = f"🗑️ {_dlabel(er['event_date'])} {er['name']} {ekind}을 취소했어요."
                            st.rerun()
                        if do_upd:
                            nds = str(nd)
                            nlabel = f"{nd.month}/{nd.day}({WEEKDAYS[nd.weekday()]})"
                            err = ""
                            if ekind == "보강":
                                s_str, e_str = ns.strftime("%H:%M"), ne.strftime("%H:%M")
                                day_sess = load_sessions(nd, nd)
                                if not day_sess.empty:
                                    day_sess = day_sess[~day_sess["canceled"].astype(bool)]
                                    day_sess = day_sess[day_sess["event_id"].fillna(-1).astype(int) != eid]   # 자기 자신은 빼고
                                    day_sess = day_sess[(day_sess["start_time"] < e_str) & (day_sess["end_time"] > s_str)]
                                if e_str <= s_str:
                                    err = "종료 시각이 시작 시각보다 늦어야 해요. (오후 7시는 19:00)"
                                elif not day_sess.empty:
                                    err = "같은 시간에 다른 수업이 있어요: " + ", ".join(
                                        f"{c.start_time}~{c.end_time} {c.name}" for c in day_sess.itertuples())
                            else:
                                s_str = e_str = None
                                if tt_sched[(tt_sched["class_id"] == ecid) & (tt_sched["weekday"] == nd.weekday())].empty:
                                    err = f"{nlabel}에는 이 반의 정규 수업이 없어서 휴강으로 옮길 수 없어요."
                                else:
                                    with engine.connect() as conn:
                                        dup = conn.execute(text("""SELECT 1 FROM class_events WHERE class_id = :c AND event_date = :d
                                                                   AND kind = '휴강' AND id <> :id"""),
                                                           {"c": ecid, "d": nds, "id": eid}).fetchone()
                                    if dup:
                                        err = f"{nlabel}은 이미 휴강으로 잡혀 있어요."
                            if err:
                                st.warning(err)
                            else:
                                with engine.begin() as conn:
                                    conn.execute(text("""UPDATE class_events SET event_date = :d, start_time = :s,
                                                         end_time = :e, memo = :m WHERE id = :id"""),
                                                 {"d": nds, "s": s_str, "e": e_str, "m": nm.strip(), "id": eid})
                                st.session_state.pop("ev_tbl", None)
                                st.session_state["ev_open"] = True
                                st.session_state["flash"] = (f"✏️ {er['name']} {ekind}을 {nlabel}"
                                                             + (f" {s_str}~{e_str}" if s_str else "") + "로 고쳤어요.")
                                st.rerun()

    # ---------- 주간 시간표 (실제 날짜 기준) ----------
    # [수정 28] 반 페이지 바로가기
    if not tt_cls.empty:
        # [수정 37] 제목은 진하고 굵게, 반 버튼은 볼록한 버튼으로 (화면을 바꾸는 버튼 규칙)
        st.markdown("""
        <style>
        [class*="st-key-tt_jump_"] button {
            background: linear-gradient(180deg, #ffffff 0%, #eef0f4 100%);
            border: 1px solid #d5d9e0;
            border-radius: 12px;
            box-shadow: 0 4px 0 #c3c8d1, 0 6px 10px rgba(0, 0, 0, 0.08);
            transition: transform 0.08s, box-shadow 0.08s;
        }
        [class*="st-key-tt_jump_"] button p { font-size: 1.02rem; font-weight: 700; color: #31333f; }
        [class*="st-key-tt_jump_"] button:hover {
            transform: translateY(-1px);
            box-shadow: 0 5px 0 #c3c8d1, 0 8px 14px rgba(0, 0, 0, 0.12);
            border-color: #e63c3c; color: #e63c3c;
        }
        [class*="st-key-tt_jump_"] button:active { transform: translateY(3px); box-shadow: 0 1px 0 #c3c8d1; }
        </style>
        <div style="font-size:1.08rem;font-weight:700;color:#262730;margin:4px 0 6px 0">
            🏫 반 페이지 바로가기
            <span style="font-size:0.85rem;font-weight:500;color:#5f6475;margin-left:6px">반을 누르면 학생·진도·과제 현황으로 가요</span>
        </div>
        """, unsafe_allow_html=True)
        jump_cols = st.columns(min(len(tt_cls), 5))
        for k, c_ in enumerate(tt_cls.itertuples()):
            jump_cols[k % len(jump_cols)].button(c_.name, key=f"tt_jump_{c_.id}", on_click=go_class,
                                                  args=(c_.id,), width="stretch")
    wk = st.radio("보기", ["이번 주", "다음 주"], horizontal=True, key="tt_week", label_visibility="collapsed")
    monday = t0 - timedelta(days=t0.weekday()) + timedelta(days=7 if wk == "다음 주" else 0)
    sunday = monday + timedelta(days=6)
    sess = load_sessions(monday, sunday)

    if sess.empty:
        st.info("이 주에는 수업이 없습니다. '반·시간표 관리'에서 반과 수업 시간을 등록해 주세요.")
    else:
        live = sess[~sess["canceled"].astype(bool)]
        total_min = sum(minutes(r.end_time) - minutes(r.start_time) for r in live.itertuples() if r.start_time and r.end_time)
        n_mk = int((sess["kind"] == "보강").sum())
        n_cx = int(sess["canceled"].sum())
        cap_col, tog_col = st.columns([3, 1])
        cap_col.caption(
            f"{monday.month}/{monday.day} ~ {sunday.month}/{sunday.day} · 수업 {len(live)}회 · 총 {total_min // 60}시간 {total_min % 60}분"
            + (f" · 🔁 보강 {n_mk}" if n_mk else "") + (f" · 🚫 휴강 {n_cx}" if n_cx else "")
            + " · ✅ 출결을 기록한 수업 · 카드에 마우스를 올리면 학생 이름이 보여요")
        show_names = tog_col.toggle("학생 이름 펼쳐 보기", key="tt_show_names",
                                    help="휴대폰처럼 마우스가 없을 때 켜 두면 카드에 이름이 바로 보여요.")

        # 마우스를 올리면 뜨는 말풍선 모양
        st.markdown("""
        <style>
        .tt-card { position: relative; cursor: default; transition: box-shadow 0.12s, transform 0.12s; }
        .tt-card:hover, .tt-card:focus { box-shadow: 0 6px 14px rgba(0,0,0,0.12) !important; transform: translateY(-1px); outline: none; }
        .tt-pop {
            display: none; position: absolute; left: 0; right: 0; top: calc(100% + 6px); z-index: 1000;
            background: #262730; color: #ffffff; border-radius: 10px; padding: 10px 12px;
            font-size: 0.82rem; line-height: 1.6; box-shadow: 0 10px 24px rgba(0,0,0,0.22);
            word-break: keep-all;
        }
        .tt-pop::before {
            content: ""; position: absolute; top: -6px; left: 18px;
            border-left: 6px solid transparent; border-right: 6px solid transparent; border-bottom: 6px solid #262730;
        }
        .tt-pop b { color: #ffb4b4; font-weight: 700; }
        .tt-card:hover .tt-pop, .tt-card:focus .tt-pop { display: block; }
        .tt-names { margin-top: 6px; padding-top: 6px; border-top: 1px dashed #d5d9e0;
                    font-size: 0.78rem; color: #31333f; line-height: 1.55; word-break: keep-all; }
        .tt-tag { display: inline-block; font-size: 0.7rem; font-weight: 700; padding: 1px 7px; border-radius: 999px; margin-bottom: 3px; }
        [data-testid="stColumn"], [data-testid="column"] { overflow: visible !important; }
        /* 마우스를 올린 카드를 아래 카드보다 위로 올려서 말풍선이 가려지지 않게 */
        [data-testid="stElementContainer"]:has(.tt-card:hover),
        [data-testid="stElementContainer"]:has(.tt-card:focus),
        .element-container:has(.tt-card:hover) { position: relative; z-index: 1000; }
        </style>
        """, unsafe_allow_html=True)

        # [수정 50] 평일은 같은 시작 시간끼리 같은 줄에 오도록 한 장의 격자로 그림
        #   - 평일(월~금): 이번 주 평일 수업의 시작 시간마다 한 줄 → 시간대별 높이가 맞음
        #   - 주말(토·일): 시작 시간이 달라서 위에서부터 차례로 쌓음
        #   - 휴대폰처럼 좁은 화면에서는 요일별로 위아래로 이어서 보여 줌
        with engine.connect() as conn:
            # [수정 51] 출결을 기록한 수업 = 한 수업
            done_df = rq(text("""
                SELECT DISTINCT class_id, event_date FROM attendance
                WHERE class_id IS NOT NULL AND event_date BETWEEN :a AND :b
            """), conn, params={"a": str(monday), "b": str(sunday)})
        done_set = {(int(c), d) for c, d in zip(done_df["class_id"], done_df["event_date"])}

        def tt_card_html(r, is_today):
            stu = names_map.get(r.class_id, [])
            done = (not r.canceled) and (int(r.class_id), r.date) in done_set
            stu_txt = ", ".join(html.escape(n) for n in stu) if stu else "배정된 학생이 없어요"
            memo_html = f"<br>📝 {html.escape(r.memo)}" if r.memo else ""
            if r.canceled:
                border, bg, tag = "#c3c8d1", "#f4f5f8", "<span class='tt-tag' style='background:#e3e6ee;color:#5f6475'>🚫 휴강</span><br>"
                name_html = f"<span style='text-decoration:line-through;color:#8b93a7'>{html.escape(r.name)}</span>"
            elif r.kind == "보강" and done:
                border, bg, tag = "#2e9e5b", "#f2fbf5", "<span class='tt-tag' style='background:#d6f2e0;color:#1d6b3c'>✅ 보강 완료</span><br>"
                name_html = html.escape(r.name)
            elif r.kind == "보강":
                border, bg = "#f2a33a", "#fffaf2"
                tag = ("<span class='tt-tag' style='background:#fde9c8;color:#8a4b00'>"
                       + ("🔁 보강 예정" if r.date >= str(t0) else "⚠️ 보강 · 기록 없음") + "</span><br>")
                name_html = html.escape(r.name)
            else:
                border, bg, tag = ("#ff4b4b" if is_today else "#8b93a7"), "#ffffff", ""
                name_html = html.escape(r.name)
            done_txt = " · <span style='color:#2e9e5b;font-weight:700'>✅ 기록함</span>" if done else ""
            # 이름을 펼쳐 둔 상태면 카드 안에, 아니면 마우스를 올렸을 때 말풍선으로
            names_block = (f"<div class='tt-names'>{stu_txt}{memo_html}</div>" if show_names else
                           f"<div class='tt-pop'><b>{html.escape(r.name)}</b> · {len(stu)}명<br>{stu_txt}{memo_html}</div>")
            return (f"<div class='tt-card' tabindex='0' style='border:1px solid #d5d9e0;border-left:5px solid {border};border-radius:8px;"
                    f"padding:8px 10px;background:{bg};box-shadow:0 2px 4px rgba(0,0,0,0.06)'>"
                    f"{tag}<div style='font-size:0.8rem;color:#5f6475'>{r.start_time}~{r.end_time}</div>"
                    f"<div style='font-weight:700;font-size:0.92rem;line-height:1.35;margin:2px 0;word-break:keep-all'>{name_html}</div>"
                    f"<div style='font-size:0.78rem;color:#808495'>학생 {len(stu)}명{done_txt}</div>{names_block}</div>")

        wk_dates = {str(monday + timedelta(days=i)) for i in range(5)}
        slots = sorted({sv(x) for x in sess[sess["date"].isin(wk_dates)]["start_time"]})
        slot_row = {t_: k + 2 for k, t_ in enumerate(slots)}       # 1줄째는 요일 머리
        n_rows = max(len(slots), 1)
        cells = []
        for i in range(7):
            d = monday + timedelta(days=i)
            is_today = d == t0
            head_bg = "#ff4b4b" if is_today else "#e8eaf0"
            head_fg = "#ffffff" if is_today else "#31333f"
            cells.append(
                f"<div class='tt-head' style='grid-column:{i + 1};grid-row:1;background:{head_bg};color:{head_fg}'>"
                f"{WEEKDAYS[i]}{' · 오늘' if is_today else ''}"
                f"<div style='font-size:0.75rem;font-weight:500;opacity:0.85'>{d.month}/{d.day}</div></div>")
            day = sess[sess["date"] == str(d)]
            if day.empty:
                cells.append(f"<div class='tt-cell tt-empty' style='grid-column:{i + 1};grid-row:2'>수업 없음</div>")
            elif i < 5:
                for t_, grp in day.groupby(day["start_time"].map(sv), sort=True):
                    cells.append(f"<div class='tt-cell tt-row' style='grid-column:{i + 1};grid-row:{slot_row[t_]}'>"
                                 + "".join(tt_card_html(r, is_today) for r in grp.itertuples()) + "</div>")
            else:
                cells.append(f"<div class='tt-cell tt-stack' style='grid-column:{i + 1};grid-row:2 / span {n_rows}'>"
                             + "".join(tt_card_html(r, is_today) for r in day.itertuples()) + "</div>")
        st.markdown("""
        <style>
        .tt-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); column-gap: 14px; row-gap: 8px;
                   align-items: stretch; }
        .tt-head { text-align: center; padding: 6px 0; border-radius: 10px; font-weight: 700; line-height: 1.3; }
        .tt-cell { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
        .tt-row .tt-card { flex: 1; }          /* 같은 줄 카드는 높이도 맞춤 */
        .tt-stack, .tt-empty { align-self: start; }
        .tt-empty { text-align: center; color: #a3a8b8; font-size: 0.85rem; padding: 12px 0; }
        .tt-card:hover, .tt-card:focus { z-index: 1000; }
        @media (max-width: 640px) {
            .tt-grid { grid-template-columns: 1fr; }
            .tt-grid > div { grid-column: auto !important; grid-row: auto !important; }
            .tt-head { margin-top: 10px; }
        }
        </style>
        """, unsafe_allow_html=True)
        st.markdown("<div class='tt-grid'>" + "".join(cells) + "</div>", unsafe_allow_html=True)

# 8. 반·시간표 관리 [수정 12]
elif menu == MENU_CLASS:
    st.header("🏫 반·시간표 관리")
    with engine.connect() as conn:
        classes_all = rq("SELECT id, name, grade, notes, active FROM classes ORDER BY active DESC, name", conn)
        sched_all = rq("SELECT id, class_id, weekday, start_time, end_time FROM class_schedules ORDER BY weekday, start_time", conn)
        counts = rq(f"""
            SELECT cm.class_id, COUNT(*) AS n FROM class_members cm JOIN members m ON m.id = cm.member_id
            {ACTIVE_ONLY.replace('status', 'm.status')} GROUP BY cm.class_id
        """, conn)
    count_map = dict(zip(counts["class_id"], counts["n"]))

    # 전체 반 한눈에 보기
    if classes_all.empty:
        st.info("아직 만든 반이 없습니다. 아래 '① 반 만들기·수정'에서 첫 반을 만들어 보세요.")
    else:
        overview = pd.DataFrame({
            "반 이름": classes_all["name"],
            "학년": classes_all["grade"].fillna(""),
            "수업 시간": [schedule_text(sched_all[sched_all["class_id"] == i]) or "미등록" for i in classes_all["id"]],
            "학생 수": [f"{count_map.get(i, 0)}명" for i in classes_all["id"]],
            "상태": ["운영 중" if a else "운영 종료" for a in classes_all["active"]],
        })
        # [수정 26] 반을 고르면 그 반 학생이 버튼으로 나오고, 누르면 종합 조회로 이동
        st.caption("👆 맨 왼쪽 네모 칸을 누르면 그 반 학생 목록이 보여요.")
        ev_cls = st.dataframe(overview, hide_index=True, width="stretch",
                              on_select="rerun", selection_mode="single-row", key="class_overview_tbl")
        if ev_cls.selection.rows:
            crow = classes_all.iloc[ev_cls.selection.rows[0]]
            with engine.connect() as conn:
                c_students = rq(text("""
                    SELECT m.id, m.name, m.group_name FROM class_members cm JOIN members m ON m.id = cm.member_id
                    WHERE cm.class_id = :c AND (m.status = '재원' OR m.status IS NULL) ORDER BY m.name
                """), conn, params={"c": int(crow["id"])})
            with st.container(border=True):
                hc1, hc2 = st.columns([3, 1])
                hc1.markdown(f"**👥 {crow['name']}** 학생 {len(c_students)}명 · 이름을 누르면 종합 조회로 이동해요")
                hc2.button("🏫 반 페이지 →", key=f"cls_page_{crow['id']}", on_click=go_class,
                           args=(int(crow["id"]),), type="primary", width="stretch")
                if c_students.empty:
                    st.caption("배정된 학생이 없어요. 아래 ③ 학생 배정에서 추가해 주세요.")
                else:
                    btn_cols = st.columns(4)
                    for k, stu in enumerate(c_students.itertuples()):
                        btn_cols[k % 4].button(f"👤 {stu.name}", key=f"cls_stu_{crow['id']}_{stu.id}",
                                               on_click=go_student, args=(stu.id,), width="stretch",
                                               help=sv(stu.group_name, "소속 없음"))

    tab1, tab2, tab3 = st.tabs(["① 반 만들기·수정", "② 수업 시간", "③ 학생 배정"])

    # ---- ① 반 만들기·수정 ----
    with tab1:
        c_new, c_edit = st.columns(2)
        with c_new:
            st.markdown("##### ➕ 새 반 만들기")
            with st.form("class_new_form", clear_on_submit=True):
                new_name = st.text_input("반 이름 *", placeholder="반 이름을 적어 주세요. (학년·학교·반 등)")
                new_grade = st.text_input("학년", placeholder="고1")
                new_notes = st.text_input("메모", placeholder="내신반, 교재명 등")
                if st.form_submit_button("반 만들기", type="primary"):
                    nm = new_name.strip()
                    if not nm:
                        st.warning("반 이름을 입력해 주세요.")
                    elif nm in set(classes_all["name"]):
                        st.warning("같은 이름의 반이 이미 있습니다.")
                    else:
                        with engine.begin() as conn:
                            conn.execute(text("INSERT INTO classes (name, grade, notes, active) VALUES (:n, :g, :no, TRUE)"),
                                         {"n": nm, "g": new_grade.strip(), "no": new_notes.strip()})
                        st.session_state["flash"] = "✅ " + f"'{nm}'을 만들었어요. 이어서 ② 수업 시간, ③ 학생 배정을 해 주세요."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                        st.rerun()

        with c_edit:
            st.markdown("##### ✏️ 반 정보 수정")
            if classes_all.empty:
                st.caption("수정할 반이 없습니다.")
            else:
                ed_opts = {r["name"]: int(r["id"]) for _, r in classes_all.iterrows()}
                ed_name_sel = st.selectbox("수정할 반", list(ed_opts.keys()), key="class_edit_sel")
                ed_id = ed_opts[ed_name_sel]
                cur = classes_all[classes_all["id"] == ed_id].iloc[0]
                with st.form(f"class_edit_form_{ed_id}"):
                    e_name = st.text_input("반 이름 *", value=cur["name"])
                    e_grade = st.text_input("학년", value=sv(cur["grade"]))
                    e_notes = st.text_input("메모", value=sv(cur["notes"]))
                    e_active = st.checkbox("운영 중 (끄면 시간표·오늘 화면에서 숨겨짐)", value=bool(cur["active"]))
                    confirm_cls_del = st.checkbox("이 반을 완전히 삭제합니다 (수업 시간·학생 배정도 삭제, 출결 기록은 남음)")
                    s1, s2 = st.columns(2)
                    save_cls = s1.form_submit_button("수정 저장")
                    del_cls = s2.form_submit_button("반 삭제", type="primary")
                    if save_cls:
                        nm = e_name.strip()
                        if not nm:
                            st.warning("반 이름을 입력해 주세요.")
                        elif nm != cur["name"] and nm in set(classes_all["name"]):
                            st.warning("같은 이름의 반이 이미 있습니다.")
                        else:
                            with engine.begin() as conn:
                                conn.execute(text("UPDATE classes SET name=:n, grade=:g, notes=:no, active=:a WHERE id=:id"),
                                             {"n": nm, "g": e_grade.strip(), "no": e_notes.strip(), "a": e_active, "id": ed_id})
                            st.session_state["flash"] = "✅ " + "반 정보를 수정했어요."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                            st.rerun()
                    if del_cls:
                        if not confirm_cls_del:
                            st.warning("삭제하려면 위의 확인 칸을 먼저 체크해 주세요. 학기가 끝난 반은 삭제보다 '운영 중'을 끄는 걸 권해요.")
                        else:
                            with engine.begin() as conn:
                                conn.execute(text("DELETE FROM classes WHERE id = :id"), {"id": ed_id})
                            st.session_state["flash"] = "✅ " + "반을 삭제했어요."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                            st.rerun()

    # ---- ② 수업 시간 ----
    with tab2:
        if classes_all.empty:
            st.info("먼저 ①에서 반을 만들어 주세요.")
        else:
            sc_opts = {r["name"]: int(r["id"]) for _, r in classes_all.iterrows()}
            sc_name = st.selectbox("반 선택", list(sc_opts.keys()), key="sched_class_sel")
            sc_id = sc_opts[sc_name]
            my = sched_all[sched_all["class_id"] == sc_id]

            c_list, c_add = st.columns([1, 1])
            with c_list:
                st.markdown(f"##### 🕒 {sc_name} 수업 시간")
                if my.empty:
                    st.caption("등록된 수업 시간이 없습니다. 오른쪽에서 추가해 주세요.")
                for r in my.itertuples():
                    x, y = st.columns([3, 1])
                    x.markdown(md(f"**{WEEKDAYS[int(r.weekday)]}요일**　{r.start_time} ~ {r.end_time}"))
                    if y.button("🗑️ 삭제", key=f"del_sched_{r.id}"):
                        with engine.begin() as conn:
                            conn.execute(text("DELETE FROM class_schedules WHERE id = :id"), {"id": int(r.id)})
                        st.rerun()

            with c_add:
                st.markdown("##### ➕ 수업 시간 추가")
                with st.form(f"sched_add_form_{sc_id}"):
                    wd_label = st.selectbox("요일", [f"{d}요일" for d in WEEKDAYS], index=5)
                    t1, t2 = st.columns(2)
                    t_start = t1.time_input("시작", value=dtime(20, 30), step=300)
                    t_end = t2.time_input("종료", value=dtime(22, 0), step=300)
                    if st.form_submit_button("추가", type="primary"):
                        wd = [f"{d}요일" for d in WEEKDAYS].index(wd_label)
                        s_str, e_str = t_start.strftime("%H:%M"), t_end.strftime("%H:%M")
                        overlap = my[(my["weekday"] == wd) & (my["start_time"] < e_str) & (my["end_time"] > s_str)]
                        if e_str <= s_str:
                            st.warning("종료 시각이 시작 시각보다 늦어야 해요. (오후 2시는 14:00)")
                        elif not overlap.empty:
                            st.warning("같은 요일에 겹치는 수업 시간이 이미 있어요.")
                        else:
                            with engine.begin() as conn:
                                conn.execute(text("""
                                    INSERT INTO class_schedules (class_id, weekday, start_time, end_time)
                                    VALUES (:c, :w, :s, :e)
                                """), {"c": sc_id, "w": wd, "s": s_str, "e": e_str})
                            st.session_state["flash"] = "✅ " + f"{wd_label} {s_str}~{e_str} 추가했어요."  # [수정 31] 화면을 새로 그린 뒤에도 보이는 알림
                            st.rerun()

    # ---- ③ 학생 배정 ----
    with tab3:
        if classes_all.empty:
            st.info("먼저 ①에서 반을 만들어 주세요.")
        else:
            as_opts = {r["name"]: int(r["id"]) for _, r in classes_all.iterrows()}
            as_name = st.selectbox("반 선택", list(as_opts.keys()), key="assign_class_sel")
            as_id = as_opts[as_name]
            with engine.connect() as conn:
                students = rq(f"SELECT id, name, group_name FROM members {ACTIVE_ONLY} ORDER BY group_name, name", conn)
                current = rq(text("SELECT member_id FROM class_members WHERE class_id = :c"), conn, params={"c": as_id})
            if students.empty:
                st.info("먼저 '구성원 등록/목록'에서 학생을 등록해 주세요.")
            else:
                label_of = {int(r["id"]): f"{r['name']} ({sv(r['group_name'], '소속 없음')}) · ID {r['id']}" for _, r in students.iterrows()}
                cur_ids = [int(i) for i in current["member_id"] if int(i) in label_of]
                # [수정 16] 양식(form) 안에 넣어서, 학생을 고르는 동안에는 화면을 다시 그리지 않음
                #           → '저장'을 누를 때 한 번만 실행되어 흐려짐이 없어짐
                st.caption(f"현재 저장된 학생 {len(cur_ids)}명 · 다 고른 뒤 '저장'을 누르세요")
                with st.form(f"assign_form_{as_id}"):
                    picked = st.multiselect(
                        f"{as_name} 학생 (이름을 입력하면 검색돼요)",
                        options=list(label_of.keys()),
                        default=cur_ids,
                        format_func=lambda i: label_of[i],
                    )
                    save_assign = st.form_submit_button("💾 학생 배정 저장", type="primary")
                if save_assign:
                    with engine.begin() as conn:
                        conn.execute(text("DELETE FROM class_members WHERE class_id = :c"), {"c": as_id})
                        for mid in picked:
                            conn.execute(text("INSERT INTO class_members (class_id, member_id) VALUES (:c, :m)"),
                                         {"c": as_id, "m": int(mid)})
                    added, removed = set(picked) - set(cur_ids), set(cur_ids) - set(picked)
                    st.session_state["flash"] = f"✅ {as_name} 학생 배정 저장 · 총 {len(picked)}명 (추가 {len(added)}명, 제외 {len(removed)}명)"
                    st.rerun()

# 9. 반별 종합 조회 [수정 28] — 학생 페이지의 짝: 반 하나에 관한 모든 것을 한 화면에
elif menu == MENU_CLASSVIEW:
    st.header("🏫 반별 종합 조회")
    ss = st.session_state
    t0 = today_kst()
    with engine.connect() as conn:
        cv_all = rq("SELECT id, name, grade, notes, active FROM classes ORDER BY active DESC, name", conn)

    if cv_all.empty:
        st.info("아직 만든 반이 없습니다. '반·시간표 관리'에서 반을 만들어 주세요.")
    else:
        cv_label = {int(r["id"]): r["name"] + ("" if r["active"] else " · 운영 종료") for _, r in cv_all.iterrows()}
        # 다른 화면에서 반을 눌러 넘어왔으면 그 반을 선택
        if "cv_target_id" in ss:
            tid = ss.pop("cv_target_id")
            if tid in cv_label:
                ss["cv_class"] = tid
        if ss.get("cv_class") not in cv_label:
            # [수정 29] 사이드바로 다시 들어오면 마지막으로 보던 반을 그대로
            ss["cv_class"] = ss["cv_last_id"] if ss.get("cv_last_id") in cv_label else list(cv_label.keys())[0]
        cv_id = st.selectbox("조회할 반", list(cv_label.keys()), format_func=lambda i: cv_label[i], key="cv_class")
        ss["cv_last_id"] = int(cv_id)
        crow = cv_all[cv_all["id"] == cv_id].iloc[0]
        cv_name = crow["name"]

        with engine.connect() as conn:
            cv_sched = rq(text(
                "SELECT weekday, start_time, end_time FROM class_schedules WHERE class_id = :c ORDER BY weekday, start_time"
            ), conn, params={"c": cv_id})
            cv_stu = rq(text("""
                SELECT m.id, m.name, m.group_name FROM class_members cm JOIN members m ON m.id = cm.member_id
                WHERE cm.class_id = :c AND (m.status = '재원' OR m.status IS NULL) ORDER BY m.name
            """), conn, params={"c": cv_id})
            cv_parent = rq(text("""
                SELECT member_id, MAX(log_date) AS last_parent FROM logs
                WHERE target IN ('학부모', '둘 다') GROUP BY member_id
            """), conn)
            cv_att = rq(text("""
                SELECT member_id, event_date, status, COALESCE(homework_status, '') AS hw
                FROM attendance WHERE class_id = :c
            """), conn, params={"c": cv_id})
            cv_quiz = rq(text("""
                SELECT member_id, record_date, category, score, max_score, quiz_format
                FROM scores WHERE exam_type = '수업 테스트' AND class_id = :c
            """), conn, params={"c": cv_id})
            cv_ls = rq(text("""
                SELECT lesson_date, content, homework, due_date, notes FROM lessons
                WHERE class_id = :c ORDER BY lesson_date DESC LIMIT 12
            """), conn, params={"c": cv_id})
            cv_ev = rq(text("""
                SELECT event_date, kind, start_time, end_time, memo FROM class_events
                WHERE class_id = :c AND event_date >= :t ORDER BY event_date
            """), conn, params={"c": cv_id, "t": str(t0)})

        # ---- 머리말 ----
        st.markdown(f"### 🏫 {cv_name}" + (f"  ·  {sv(crow['grade'])}" if sv(crow["grade"]) else "")
                    + ("" if crow["active"] else "  ·  운영 종료"))
        st.write(md(f"🕒 수업 시간: {schedule_text(cv_sched) or '미등록'}"
                    + (f"  |  📝 {sv(crow['notes'])}" if sv(crow["notes"]) else "")))
        if not cv_ev.empty:
            st.info(md("📌 다가오는 일정: " + " / ".join(
                ("🔁 보강 " if e.kind == "보강" else "🚫 휴강 ")
                + f"{datetime.strptime(e.event_date, '%Y-%m-%d').month}/{datetime.strptime(e.event_date, '%Y-%m-%d').day}"
                + f"({WEEKDAYS[datetime.strptime(e.event_date, '%Y-%m-%d').weekday()]})"
                + (f" {sv(e.start_time)}" if sv(e.start_time) else "")
                + (f" {sv(e.memo)}" if sv(e.memo) else "")
                for e in cv_ev.itertuples())))

        # ---- 이 반에서 바로 할 일 ----
        a1, a2, a3 = st.columns(3)
        a1.button("📅 출결·수업 기록 →", key="cv_go_att", on_click=go_class_attendance, args=(cv_name, int(cv_id)), width="stretch")
        a2.button("📝 시험 기록 →", key="cv_go_quiz", on_click=go_class_quiz, args=(cv_name, int(cv_id)), width="stretch",
                  help="수업 테스트 칸이 이 반으로 맞춰진 채 열려요. 모의고사·내신·기타로 바꿔 기록해도 돼요.")
        a3.button("🔁 보강·휴강 잡기 →", key="cv_go_ev", on_click=go_class_event, args=(cv_name, int(cv_id)), width="stretch")

        # ---- 한눈에 보는 숫자 ----
        stu_ids = set(cv_stu["id"])
        att_now = cv_att[cv_att["member_id"].isin(stu_ids)]
        hw_rows = att_now[att_now["hw"].isin(HW_CHECKED)]
        qz_now = cv_quiz[cv_quiz["member_id"].isin(stu_ids)].copy()
        if not qz_now.empty:
            qz_now["rate"] = qz_now["score"].astype(float) / qz_now["max_score"].fillna(100).astype(float) * 100
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("학생", f"{len(cv_stu)}명")
        k2.metric("출석률", f"{att_now['status'].isin(['출석', '보강완료']).mean() * 100:.0f}%" if len(att_now) else "-",
                  help="이 반 수업에서의 출석·보강완료 비율")
        k3.metric("과제 완료율", f"{(hw_rows['hw'] == '완료').mean() * 100:.0f}%" if len(hw_rows) else "-",
                  help=hw_summary(hw_rows.rename(columns={"hw": "과제"})) or "아직 과제 검사 기록이 없어요")
        k4.metric("수업 테스트 평균", f"{qz_now['rate'].mean():.0f}%" if len(qz_now) else "-",
                  help=f"{qz_now.groupby(['record_date', 'category']).ngroups}회 실시" if len(qz_now) else "아직 테스트 기록이 없어요")

        st.divider()
        left, right = st.columns([1.15, 1])

        # ---- 학생별 현황 (누르면 학생 페이지로) ----
        with left:
            st.subheader("👥 학생별 현황")
            if cv_stu.empty:
                st.caption("배정된 학생이 없어요. '반·시간표 관리 → ③ 학생 배정'에서 추가해 주세요.")
            else:
                rows = []
                last_map = dict(zip(cv_parent["member_id"], cv_parent["last_parent"]))
                no_contact = []
                for s_ in cv_stu.itertuples():
                    lp = last_map.get(s_.id)
                    lp_gap = (t0 - datetime.strptime(lp, "%Y-%m-%d").date()).days if lp else None
                    if lp_gap is None or lp_gap > 30:
                        no_contact.append(s_.name)
                    a_ = att_now[att_now["member_id"] == s_.id]
                    h_ = a_[a_["hw"].isin(HW_CHECKED)]
                    q_ = qz_now[qz_now["member_id"] == s_.id] if len(qz_now) else qz_now
                    absent = int((a_["status"] == "결석").sum())
                    rows.append({
                        "이름": s_.name,
                        "소속": sv(s_.group_name),
                        "출석률": f"{a_['status'].isin(['출석', '보강완료']).mean() * 100:.0f}%" if len(a_) else "-",
                        "결석": f"{absent}회" if len(a_) else "-",
                        "과제 완료": f"{(h_['hw'] == '완료').mean() * 100:.0f}%" if len(h_) else "-",
                        "테스트 평균": f"{q_['rate'].mean():.0f}%" if len(q_) else "-",
                        "학부모 연락": (f"{lp_gap}일 전" + (" ⚠️" if lp_gap > 30 else "")) if lp_gap is not None else "없음",
                    })
                student_table(pd.DataFrame(rows), cv_stu["id"].tolist(), cv_stu["name"].tolist(), "cv_stu_tbl",
                              hint="👆 맨 왼쪽 네모 칸을 누르면 그 학생의 종합 조회로 갈 수 있어요.")
                if no_contact:
                    st.warning(f"👪 한 달 넘게 학부모 연락이 없는 학생 {len(no_contact)}명: " + ", ".join(no_contact))

            st.subheader("✏️ 수업 테스트 결과")
            if qz_now.empty:
                st.caption("아직 이 반의 수업 테스트 기록이 없어요.")
            else:
                qs = (qz_now.groupby(["record_date", "category"])
                      .agg(응시=("member_id", "count"), 평균=("rate", "mean"), 최고=("rate", "max"), 최저=("rate", "min"))
                      .reset_index().sort_values("record_date", ascending=False))
                qs_view = pd.DataFrame({
                    "날짜": [d[5:].replace("-", "/") for d in qs["record_date"]],
                    "테스트": qs["category"],
                    "응시": [f"{n}명" for n in qs["응시"]],
                    "평균 정답률": [f"{v:.0f}%" for v in qs["평균"]],
                    "최고·최저": [f"{a:.0f}% · {b:.0f}%" for a, b in zip(qs["최고"], qs["최저"])],
                })
                st.dataframe(qs_view, hide_index=True, width="stretch")

        # ---- 수업 진도 ----
        with right:
            st.subheader("📖 최근 수업 진도")
            if cv_ls.empty:
                st.caption("아직 수업 기록이 없어요. '출결·수업 기록'에서 수업 내용과 과제를 적으면 여기에 쌓여요.")
            else:
                for l_ in cv_ls.itertuples():
                    ld = datetime.strptime(l_.lesson_date, "%Y-%m-%d").date()
                    with st.container(border=True):
                        st.markdown(f"**{ld.month}/{ld.day}({WEEKDAYS[ld.weekday()]})**　{md(sv(l_.content, '(수업 내용 없음)'))}")
                        if sv(l_.homework):
                            due = f" · 제출 {sv(l_.due_date)[5:].replace('-', '/')}" if sv(l_.due_date) else ""
                            st.caption(md(f"📝 과제: {sv(l_.homework)}{due}"))
                        if sv(l_.notes):
                            st.caption(md(f"메모: {sv(l_.notes)}"))


# 6. 데이터 백업 (CSV/엑셀 다운로드)
elif menu == MENU_BACKUP:
    st.header("💾 6. 전체 데이터 백업 및 엑셀(CSV) 다운로드")
    st.write("클라우드 DB에 저장된 모든 데이터를 CSV 파일로 즉시 내려받을 수 있습니다.")
    st.divider()

    with engine.connect() as conn:
        df_exp_members = rq("""
            SELECT id AS 학생ID, name AS 이름, group_name AS 소속_학교, contact AS 학생연락처,
                   parent_contact AS 학부모연락처, parent_relation AS 학부모관계, notes AS 학습메모, status AS 재원상태
            FROM members ORDER BY id ASC
        """, conn)

        df_exp_attendance = rq("""
            SELECT a.id AS 출결ID, a.event_date AS 일자, m.name AS 학생이름, m.group_name AS 소속_학교, a.status AS 출결상태,
                   COALESCE(a.homework_status, '') AS 과제검사
            FROM attendance a
            JOIN members m ON a.member_id = m.id
            ORDER BY a.event_date DESC, a.id DESC
        """, conn)

        df_exp_scores = rq("""
            SELECT s.id AS 평가ID, s.record_date AS 시험일자, m.name AS 학생이름, m.group_name AS 소속_학교,
                   COALESCE(s.exam_type, '모의고사') AS 시험종류, s.category AS 시험이름,
                   s.score AS 점수, s.max_score AS 만점, s.grade AS 등급_성취도, s.percentile AS 백분위,
                   s.exam_scope AS 시험범위, s.quiz_format AS 테스트유형,
                   s.objective_score AS 객관식, s.essay_score AS 서술형, s.school_avg AS 학교평균,
                   s.reading_score AS 독서와작문점수, s.literature_score AS 문학점수, s.grammar_score AS 화법과언어점수,
                   s.wrong_questions AS 주요오답문항, s.feedback AS 피드백
            FROM scores s
            JOIN members m ON s.member_id = m.id
            ORDER BY s.record_date DESC, s.id DESC
        """, conn)

        df_exp_logs = rq("""
            SELECT l.id AS 일지ID, l.log_date AS 상담일자, m.name AS 학생이름, m.group_name AS 소속_학교,
                   l.target AS 대상, l.method AS 방법, l.topic AS 상담주제, l.details AS 면담상세내용,
                   l.followup_date AS 다시연락일, l.followup_note AS 다시연락내용, l.followup_done AS 연락완료
            FROM logs l
            JOIN members m ON l.member_id = m.id
            ORDER BY l.log_date DESC, l.id DESC
        """, conn)

    def csv_bytes(df):
        return df.to_csv(index=False).encode('utf-8-sig')

    st.subheader("1️⃣ 전체 학생 명단")
    st.dataframe(df_exp_members, width="stretch")
    st.download_button(
        label="📥 학생 명단 CSV 다운로드",
        data=csv_bytes(df_exp_members),
        file_name=f"국어학원_학생명단_{today_kst()}.csv",
        mime="text/csv"
    )

    st.divider()

    st.subheader("2️⃣ 국어 성적 및 세부 평가 기록")
    st.dataframe(df_exp_scores, width="stretch")
    st.download_button(
        label="📥 국어 성적/평가 CSV 다운로드",
        data=csv_bytes(df_exp_scores),
        file_name=f"국어학원_성적평가기록_{today_kst()}.csv",
        mime="text/csv"
    )

    st.divider()

    st.subheader("3️⃣ 전체 출결 기록")
    st.dataframe(df_exp_attendance, width="stretch")
    st.download_button(
        label="📥 출결 기록 CSV 다운로드",
        data=csv_bytes(df_exp_attendance),
        file_name=f"국어학원_출결기록_{today_kst()}.csv",
        mime="text/csv"
    )

    st.divider()

    st.subheader("4️⃣ 상담 및 학습 면담 일지")
    st.dataframe(df_exp_logs, width="stretch")
    st.download_button(
        label="📥 상담 일지 CSV 다운로드",
        data=csv_bytes(df_exp_logs),
        file_name=f"국어학원_상담일지_{today_kst()}.csv",
        mime="text/csv"
    )

    st.divider()

    # [수정 12] 반·시간표 백업
    st.subheader("5️⃣ 반·시간표 및 수강생")
    with engine.connect() as conn:
        df_exp_classes = rq("""
            SELECT c.name AS 반이름, c.grade AS 학년,
                   CASE WHEN c.active THEN '운영 중' ELSE '운영 종료' END AS 상태,
                   (SELECT string_agg(substr('월화수목금토일', s.weekday + 1, 1) || ' ' || s.start_time || '~' || s.end_time,
                                      ' · ' ORDER BY s.weekday, s.start_time)
                      FROM class_schedules s WHERE s.class_id = c.id) AS 수업시간,
                   (SELECT string_agg(m.name, ', ' ORDER BY m.name)
                      FROM class_members cm JOIN members m ON m.id = cm.member_id
                     WHERE cm.class_id = c.id) AS 수강생,
                   c.notes AS 메모
            FROM classes c ORDER BY c.name
        """, conn)
    st.dataframe(df_exp_classes, hide_index=True, width="stretch")
    st.download_button(
        label="📥 반·시간표 CSV 다운로드",
        data=csv_bytes(df_exp_classes),
        file_name=f"국어학원_반시간표_{today_kst()}.csv",
        mime="text/csv"
    )

    st.divider()

    # [수정 19] 수업 일지 백업
    st.subheader("6️⃣ 수업 일지 (수업 내용 · 과제)")
    with engine.connect() as conn:
        df_exp_lessons = rq("""
            SELECT l.lesson_date AS 수업일, c.name AS 반이름, l.content AS 수업내용,
                   l.homework AS 과제, l.due_date AS 제출일, l.notes AS 메모
            FROM lessons l JOIN classes c ON c.id = l.class_id
            ORDER BY l.lesson_date DESC, c.name
        """, conn)
    st.dataframe(df_exp_lessons.fillna(""), hide_index=True, width="stretch")
    st.download_button(
        label="📥 수업 일지 CSV 다운로드",
        data=csv_bytes(df_exp_lessons),
        file_name=f"국어학원_수업일지_{today_kst()}.csv",
        mime="text/csv"
    )

    st.divider()

    # [수정 27] 보강·휴강 일정 백업
    st.subheader("7️⃣ 보강 · 휴강 일정")
    with engine.connect() as conn:
        df_exp_events = rq("""
            SELECT e.event_date AS 날짜, e.kind AS 종류, c.name AS 반이름,
                   e.start_time AS 시작, e.end_time AS 종료, e.memo AS 메모
            FROM class_events e JOIN classes c ON c.id = e.class_id
            ORDER BY e.event_date DESC
        """, conn)
    st.dataframe(df_exp_events.fillna(""), hide_index=True, width="stretch")
    st.download_button(
        label="📥 보강·휴강 일정 CSV 다운로드",
        data=csv_bytes(df_exp_events),
        file_name=f"국어학원_보강휴강_{today_kst()}.csv",
        mime="text/csv"
    )

    st.divider()

    # [수정 56] 학생 할 일 백업
    st.subheader("8️⃣ 학생 할 일 (개별 보강 · 재시험 · 과제 재제출)")
    with engine.connect() as conn:
        df_exp_tasks = rq("""
            SELECT t.due_date AS 날짜, t.start_time AS 시간, m.name AS 이름, t.kind AS 종류,
                   COALESCE(t.method, '') AS 보강방식, t.memo AS 메모,
                   COALESCE(c.name, '') AS 반, t.origin_date AS 결석한날,
                   CASE WHEN t.done THEN '완료' ELSE '남음' END AS 상태, t.done_date AS 완료일
            FROM student_tasks t JOIN members m ON m.id = t.member_id LEFT JOIN classes c ON c.id = t.class_id
            ORDER BY t.due_date DESC
        """, conn)
    st.dataframe(df_exp_tasks.fillna(""), hide_index=True, width="stretch")
    st.download_button(
        label="📥 학생 할 일 CSV 다운로드",
        data=csv_bytes(df_exp_tasks),
        file_name=f"국어학원_학생할일_{today_kst()}.csv",
        mime="text/csv"
    )
