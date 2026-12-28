#!/usr/bin/env python3
"""
사업장 적용 법령 변경 알리미 (법령알리미)

매일 아침 국가법령정보센터 Open API와 국민참여입법센터 입법예고 API를 조회해
감시 대상 법령의 개정 공포, 시행 개시, 시행 임박, 고시 개정, 입법예고를 찾고
(선택) Claude API로 우리 사업장 영향도를 분석한 뒤 메일과 대시보드로 알린다.

표준 라이브러리만 사용한다 (별도 설치 불필요, Python 3.9 이상).

사용법
  python law_watch.py              실제 조회 + 메일 발송
  python law_watch.py --no-mail    실제 조회, 메일 대신 output/mail_preview.html 저장
  python law_watch.py --demo       예시 데이터로 미리보기 생성 (API 키 불필요)

환경변수
  LAW_OC            국가법령정보 공동활용 OC (신청 ID)
  LAWMAKING_OC      국민참여입법센터 정보공개 OC (없으면 입법예고 생략)
  ANTHROPIC_API_KEY Claude API 키 (없으면 AI 분석 생략)
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, MAIL_FROM, MAIL_TO(쉼표 구분)
  DASHBOARD_URL     메일 하단에 넣을 대시보드 주소 (선택)
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import shutil
import smtplib
import ssl
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

BASE = Path(__file__).resolve().parent
KST = dt.timezone(dt.timedelta(hours=9))

LAW_SEARCH = "http://www.law.go.kr/DRF/lawSearch.do"
LAW_SERVICE = "http://www.law.go.kr/DRF/lawService.do"
PRELEG_LIST = "https://www.lawmaking.go.kr/rest/ogLmPp.xml"
CLAUDE_URL = "https://api.anthropic.com/v1/messages"

WEEKDAY = "월화수목금토일"


def log(msg: str) -> None:
    print(f"[{dt.datetime.now(KST):%H:%M:%S}] {msg}", flush=True)


def ymd(s: str) -> dt.date | None:
    s = re.sub(r"\D", "", s or "")
    if len(s) != 8:
        return None
    try:
        return dt.date(int(s[:4]), int(s[4:6]), int(s[6:]))
    except ValueError:
        return None


def fmt_date(s: str) -> str:
    d = ymd(s)
    return d.strftime("%Y-%m-%d") if d else (s or "-")


def child(el: ET.Element, *names: str) -> str:
    """여러 후보 태그명 중 먼저 찾은 값을 돌려준다 (API 필드명 변동 대비)."""
    for n in names:
        c = el.find(n)
        if c is not None and c.text:
            return c.text.strip()
    return ""


# ---------------------------------------------------------------------------
# 데이터 소스: 실제 API / 예시 데이터
# ---------------------------------------------------------------------------
class LiveSource:
    def __init__(self, law_oc: str, lawmaking_oc: str | None):
        self.law_oc = law_oc
        self.lawmaking_oc = lawmaking_oc

    def _get(self, url: str, params: dict) -> bytes:
        qs = "?" + urllib.parse.urlencode(params)
        urls = [url + qs]
        if url.startswith("http://"):
            urls.append("https://" + url[len("http://"):] + qs)  # http가 막힐 때 https로 재시도
        last = None
        for attempt in range(4):  # 503·시간 초과 등 일시 오류 대비 재시도
            if attempt:
                time.sleep(5 * attempt)
            req = urllib.request.Request(urls[attempt % len(urls)], headers={"User-Agent": "law-watch/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read()
                time.sleep(0.5)  # 서버 부담 완화
                return data
            except Exception as e:
                last = e
        raise last

    def eflaw(self, query: str) -> bytes:
        # nw=2,3 : 시행예정 + 현행
        return self._get(LAW_SEARCH, {
            "OC": self.law_oc, "target": "eflaw", "type": "XML",
            "query": query, "nw": "2,3", "display": 100})

    def admrul(self, query: str) -> bytes:
        return self._get(LAW_SEARCH, {
            "OC": self.law_oc, "target": "admrul", "type": "XML",
            "query": query, "display": 100, "sort": "ddes"})

    def news(self, cfg: dict):
        return fetch_news(cfg)

    def law_detail(self, mst: str) -> bytes:
        return self._get(LAW_SERVICE, {
            "OC": self.law_oc, "target": "law", "type": "XML", "MST": mst})

    def prelegislation(self) -> bytes | None:
        if not self.lawmaking_oc:
            return None
        return self._get(PRELEG_LIST, {"OC": self.lawmaking_oc, "diff": "0"})


class FixtureSource:
    """예시 데이터 폴더에서 읽는다. 파일명: eflaw__<검색어>.xml 등."""

    def __init__(self, folder: Path):
        self.folder = folder

    def _read(self, name: str) -> bytes:
        p = self.folder / name
        return p.read_bytes() if p.exists() else b"<empty/>"

    def eflaw(self, query):
        return self._read(f"eflaw__{query}.xml")

    def admrul(self, query):
        return self._read(f"admrul__{query}.xml")

    def law_detail(self, mst):
        return self._read(f"detail__{mst}.xml")

    def prelegislation(self):
        return self._read("prelegislation.xml")


# ---------------------------------------------------------------------------
# 파싱
# ---------------------------------------------------------------------------
def parse_eflaw(raw: bytes, query: str) -> list[dict]:
    root = ET.fromstring(raw)
    rows = []
    for el in root.iter("law"):
        name = child(el, "법령명한글", "법령명")
        # 검색어로 시작하는 법령만 (법률, 시행령, 시행규칙). 다른 법령 본문에 섞인 결과 제외
        if not name.replace(" ", "").startswith(query.replace(" ", "")):
            continue
        mst = child(el, "법령일련번호")
        ef = child(el, "시행일자")
        rows.append({
            "key": f"{mst}_{ef}",
            "name": name,
            "law_id": child(el, "법령ID"),
            "mst": mst,
            "ef": ef,
            "anc": child(el, "공포일자"),
            "anc_no": child(el, "공포번호"),
            "kind": child(el, "제개정구분명"),
            "status": child(el, "현행연혁코드"),
            "dept": child(el, "소관부처명"),
            "link": f"https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq={mst}&efYd={ef}",
        })
    return rows


def norm_name(t: str) -> str:
    return re.sub(r"\s+", "", t.replace("ㆍ", "·").replace("・", "·"))


def rule_query(name: str) -> str:
    """고시 정식 명칭에서 검색어를 뽑는다 (가운뎃점·괄호 앞까지)."""
    q = re.split(r"[·ㆍ(]", name)[0].strip()
    return q[:30] if len(q) >= 4 else name


def parse_admrul(raw: bytes, query: str, exact: str | None = None) -> list[dict]:
    root = ET.fromstring(raw)
    rows = []
    for el in root.iter("admrul"):
        name = child(el, "행정규칙명")
        if exact is not None:
            if norm_name(name) != norm_name(exact):
                continue
        elif query.replace(" ", "") not in name.replace(" ", ""):
            continue
        seq = child(el, "행정규칙일련번호")
        rows.append({
            "key": seq,
            "name": name,
            "type": child(el, "행정규칙종류"),
            "issued": child(el, "발령일자"),
            "ef": child(el, "시행일자"),
            "kind": child(el, "제개정구분명"),
            "dept": child(el, "소관부처명"),
            "link": f"https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq={seq}",
        })
    return rows


def parse_detail(raw: bytes) -> str:
    """법령 본문 조회에서 제개정이유(없으면 개정문)를 꺼낸다."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""
    parts = ["".join(e.itertext()).strip() for e in root.iter("제개정이유내용")]
    if not any(parts):
        parts = ["".join(e.itertext()).strip() for e in root.iter("개정문내용")]
    text = "\n".join(p for p in parts if p)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def parse_prelegislation(raw: bytes | None, keywords: list[str]) -> list[dict]:
    if not raw:
        return []
    root = ET.fromstring(raw)
    rows = []
    for el in root.iter():
        if el.find("lsNm") is None:
            continue
        name = child(el, "lsNm")
        if not any(k in name for k in keywords):
            continue
        rows.append({
            "key": child(el, "ogLmPpSeq"),
            "name": name,
            "cls": child(el, "lsClsNm"),
            "dept": child(el, "asndOfiNm"),
            "pntc_no": child(el, "pntcNo"),
            "start": child(el, "stYd"),
            "end": child(el, "edYd"),
            "link": "https://opinion.lawmaking.go.kr/gcom/ogLmPp",
        })
    return rows


# ---------------------------------------------------------------------------
# 부처 보도자료 (정책브리핑 korea.kr)
# ---------------------------------------------------------------------------
KOREA_LIST = "https://www.korea.kr/briefing/pressReleaseList.do"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def http_text(url: str, tries: int = 3) -> str:
    last = None
    for i in range(tries):
        if i:
            time.sleep(4 * i)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "ko-KR,ko;q=0.9"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
    raise last


def parse_korea_press(page: str) -> list[dict]:
    i = page.find('<div class="list_type">')
    seg = page[i:] if i >= 0 else page
    items = []
    for m in re.finditer(r'<a href="(/briefing/pressReleaseView\.do\?newsId=(\d+)[^"]*)"[^>]*>(.*?)</a>', seg, re.S):
        body = m.group(3)
        title = re.search(r"<strong>(.*?)</strong>", body, re.S)
        lead = re.search(r'<span class="lead">(.*?)</span>', body, re.S)
        src = re.findall(r'<span class="source">\s*<span>([^<]*)</span>\s*<span>([^<]*)</span>', body)
        if not title:
            continue
        clean = lambda t: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", t))).strip()
        items.append({
            "key": "kr" + m.group(2),
            "title": clean(title.group(1)),
            "lead": clean(lead.group(1))[:600] if lead else "",
            "date": src[0][0].strip() if src else "",
            "dept": src[0][1].strip() if src else "",
            "link": "https://www.korea.kr/briefing/pressReleaseView.do?newsId=" + m.group(2),
        })
    return items


def fetch_news(cfg: dict) -> tuple[list[dict], list[str]]:
    """감시 부처의 최근 보도자료를 모은다. 부처 필터가 안 먹으면 전체 목록에서 부처명으로 거른다."""
    depts = cfg.get("news", {}).get("depts", [])
    names = {d["name"] for d in depts}
    out, errs = {}, []
    for d in depts:
        got = []
        for url in (f"{KOREA_LIST}?repCodeType=A&repCode={d['code']}&pageIndex=1",
                    f"{KOREA_LIST}?repCode={d['code']}&pageIndex=1"):
            try:
                got = [x for x in parse_korea_press(http_text(url)) if x["dept"] == d["name"]]
            except Exception as e:
                errs.append(f"보도자료 {d['name']}: {e}")
                got = []
            if got:
                break
        for x in got:
            out[x["key"]] = x
    if depts and not out:  # 부처 필터 실패 시 전체 목록 앞쪽 몇 쪽에서 찾기
        for page in range(1, 6):
            try:
                for x in parse_korea_press(http_text(f"{KOREA_LIST}?pageIndex={page}")):
                    if x["dept"] in names:
                        out[x["key"]] = x
            except Exception as e:
                errs.append(f"보도자료 목록 {page}쪽: {e}")
                break
    return list(out.values()), errs


# ---------------------------------------------------------------------------
# AI 분석 (Claude)
# ---------------------------------------------------------------------------
AI_SYSTEM = (
    "당신은 제조업 사업장의 환경·안전 법규 담당자를 돕는 보조자다. "
    "법령 개정 이유를 읽고 주어진 사업장에 미치는 영향을 판단한다. "
    "추측은 추측이라고 밝히고, 원문에 없는 수치나 조문을 만들지 않는다. "
    "반드시 JSON 하나만 출력한다."
)

AI_PROMPT = """[사업장 정보]
{profile}

[개정 법령]
법령명: {name}
제개정구분: {kind}
공포일: {anc} / 시행일: {ef}

[제개정이유]
{reason}

판단 기준: 개정 대상이 사업장의 종별(대기 2종, 수질 3종)과 다르거나, 사업장에 없는 시설·업종·물질(자동차, 건설공사, 공동주택 등)만 대상이면 "해당없음"으로 한다. 명확하지 않으면 "낮음"으로 하고 판단근거에 확인할 점을 적는다.
위 개정이 사업장에 미치는 영향을 아래 JSON 형식으로만 답하라.
{{"요약": "개정 핵심 2~3문장", "영향도": "높음|보통|낮음|해당없음 중 하나",
 "판단근거": "사업장 정보와 연결한 1~2문장", "조치사항": ["담당자가 할 일", "..."]}}"""


def ai_analyze(cfg: dict, law: dict, reason: str) -> dict | None:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or not reason:
        return None
    body = {
        "model": cfg.get("ai_model", "claude-sonnet-5-5"),
        "max_tokens": 1024,
        "system": AI_SYSTEM,
        "messages": [{"role": "user", "content": AI_PROMPT.format(
            profile=cfg["site_profile"], name=law["name"], kind=law["kind"],
            anc=fmt_date(law["anc"]), ef=fmt_date(law["ef"]), reason=reason[:8000])}],
    }
    req = urllib.request.Request(
        CLAUDE_URL, data=json.dumps(body).encode(), method="POST",
        headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            data = json.loads(r.read())
        text = "".join(b.get("text", "") for b in data.get("content", []))
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:  # AI 실패는 알림 전체를 막지 않는다
        log(f"AI 분석 실패 ({law['name']}): {e}")
        return None


# ---------------------------------------------------------------------------
# 우리 사업장 관련성 판정
#   관련   : 우리 사업장에 해당 (메일 본문에 표시)
#   검토   : 판단이 애매함, 담당자 확인 필요 (메일 본문에 '확인 필요'로 표시)
#   무관   : 해당 없음 (메일 맨 아래 '참고' 목록에만 한 줄로 표시)
# ---------------------------------------------------------------------------
CLASS_RE = re.compile(r"제?\s*([1-5])\s*종(?!류)")
CLASS_RANGE_RE = re.compile(r"제?\s*([1-5])\s*종\s*(?:부터|~|∼|내지|에서)\s*제?\s*([1-5])\s*종")


def class_check(text: str, mine: str) -> bool | None:
    """개정 이유에 나온 사업장 종별이 우리 종별을 포함하는지. 종별 언급이 없으면 None."""
    d = int(mine[0])
    found = {int(x) for x in CLASS_RE.findall(text)}
    if not found:
        return None
    if d in found:
        return True
    if any(int(a) <= d <= int(b) for a, b in CLASS_RANGE_RE.findall(text)):
        return True
    return False


CLAUSE_SPLIT = re.compile(r"(?:(?<=고)|(?<=며)|(?<=하여)|(?<=하되))\s*,\s*|하는\s*한편,?|\.\s+|\n+|;\s*")


def _norm(t: str) -> str:
    return t.replace("ㆍ", "·").replace("・", "·").replace(" ", "")


def rule_assess(cfg: dict, row: dict, text: str) -> dict:
    """개정 이유를 문장(절) 단위로 나눠, 다른 대상(공동주택·처리업자 등)이 섞이지 않은
    절에 우리 사업장 키워드가 있을 때만 '관련'으로 본다."""
    rel = cfg.get("relevance", {})
    inc_kw = [(k, _norm(k)) for k in rel.get("include", [])]
    exc_kw = [(k, _norm(k)) for k in rel.get("exclude", [])]
    for cr in rel.get("class_rules", []):  # 종별이 다르면 무관
        if row["name"].startswith(cr["law_prefix"]):
            c = class_check(text, cr["mine"])
            if c is False:
                found = sorted({x for x in CLASS_RE.findall(text)})
                return {"level": "무관", "basis": f"대상이 {'·'.join(found)}종 사업장 (우리는 {cr['mine']})"}
    if not text:
        return {"level": "검토", "basis": "제개정이유를 받지 못함. 원문 확인 필요"}
    body = re.sub(r"^\s*(\[[^\]]*\]|<[^>]*>)\s*", "", text)
    body = re.sub(r"[◇<]?\s*(제정|개정|제·개정|제ㆍ개정)?\s*이유\s*(및\s*주요\s*내용)?\s*>?", " ", body, count=1)
    body = re.sub(r"◇\s*주요\s*내용", "\n", body)
    clauses = [c.strip() for c in CLAUSE_SPLIT.split(body) if c and len(c.strip()) > 4]
    hits, other_inc, all_exc = [], [], []
    for c in clauses:
        n = _norm(c)
        inc = [k for k, nk in inc_kw if nk in n]
        exc = [k for k, nk in exc_kw if nk in n]
        all_exc += exc
        if inc and not exc:
            hits.append((c, inc))
        elif inc:
            other_inc += inc
    if hits:
        parts = []
        for c, inc in hits[:4]:  # 해당 문장을 모두 보여줌 (최대 4개)
            c = re.sub(r"^[가-하]\.\s*", "", c).strip()
            parts.append((c if len(c) <= 70 else c[:70] + "…") + f" [{', '.join(dict.fromkeys(inc))}]")
        more = f" 외 {len(hits) - 4}건" if len(hits) > 4 else ""
        return {"level": "관련", "basis": "해당 내용: " + " / ".join(parts) + more,
                "points": [p for p in parts]}
    exc_u = list(dict.fromkeys(all_exc))
    if other_inc:
        return {"level": "무관", "basis": f"관련 단어({', '.join(dict.fromkeys(other_inc))})가 있으나 대상이 다름: {', '.join(exc_u[:4])}"}
    if exc_u:
        return {"level": "무관", "basis": "대상이 다름: " + ", ".join(exc_u[:4])}
    return {"level": "무관", "basis": "우리 사업장 관련 내용 없음" + (" (타법개정)" if "타법" in row.get("kind", "") else "")}


AI_LEVEL = {"높음": "관련", "보통": "관련", "낮음": "검토", "해당없음": "무관"}


def assess(cfg: dict, src, row: dict, state: dict, demo_ai: dict | None) -> dict:
    """공포 단위(법령일련번호)로 한 번만 판정하고 결과를 저장해 재사용한다."""
    cache = state.setdefault("relevance", {})
    if row["mst"] in cache:
        return cache[row["mst"]]
    reason = ""
    try:
        reason = parse_detail(src.law_detail(row["mst"]))
    except Exception as e:
        log(f"본문 조회 실패 {row['name']}: {e}")
    out = rule_assess(cfg, row, reason)
    out["method"] = "키워드"
    ai = demo_ai.get(row["mst"]) if demo_ai is not None else ai_analyze(cfg, row, reason)
    if ai:
        out.update(level=AI_LEVEL.get(ai.get("영향도"), out["level"]),
                   basis=ai.get("판단근거", out["basis"]), method="AI", ai=ai)
    snip = re.sub(r"^\[[^\]]*\]\s*", "", reason)
    snip = re.sub(r"◇?\s*개정이유\s*및\s*주요내용\s*", "", snip).strip()
    out["snip"] = snip[:400]
    if reason:  # 조회 실패한 건은 저장하지 않고 다음 날 다시 판정
        cache[row["mst"]] = out
    return out


# ---------------------------------------------------------------------------
# 상태 비교
# ---------------------------------------------------------------------------
def load_state(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"laws": {}, "admrul": {}, "preleg": {}, "history": [], "last_run": None}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["history"] = state["history"][-300:]
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def run_check(cfg: dict, src, state: dict, today: dt.date, demo_ai: dict | None = None) -> dict:
    result = {"events": [], "upcoming": [], "reminders": [], "admrul": [], "recent": [],
              "preleg_new": [], "preleg_open": [], "errors": [], "watch": []}

    # 1) 법령: 개정 공포 / 시행 개시
    for item in cfg["laws"]:
        q = item["query"]
        cache_rows = state.setdefault("last_rows", {})
        live = True
        try:
            rows = parse_eflaw(src.eflaw(q), q)
            cache_rows[q] = [dict(r) for r in rows]
        except Exception as e:
            result["errors"].append(f"{q}: {e}")
            result["failed_laws"] = result.get("failed_laws", 0) + 1
            if not cache_rows.get(q):
                continue
            rows = [dict(r) for r in cache_rows[q]]  # 직전 성공 결과로 표시
            live = False
        if live and not rows:
            result["errors"].append(f"{q}: 조회 결과 없음 (법령명 확인 필요)")
        first_time = q not in state["laws"]
        seen = state["laws"].setdefault(q, {})
        for r in rows:
            r["group"], r["note"] = item["group"], item["note"]
            prev = seen.get(r["key"])
            ev_type = None
            if live and not first_time:
                if prev is None:
                    ev_type = "개정 공포" if r["status"] == "시행예정" else "개정 공포·시행"
                elif prev.get("status") == "시행예정" and r["status"] == "현행":
                    ev_type = "시행 개시"
            if live:
                seen[r["key"]] = {"status": r["status"], "name": r["name"], "ef": r["ef"]}
            upcoming = r["status"] == "시행예정" and (ymd(r["ef"]) or today) >= today
            efd = ymd(r["ef"])
            recent = (r["status"] == "현행" and efd is not None
                      and 0 <= (today - efd).days <= cfg.get("recent_days", 60))
            if ev_type or upcoming or recent:
                r["rel"] = assess(cfg, src, r, state, demo_ai)
            if recent:
                result["recent"].append(dict(r, ago=(today - efd).days))
            if ev_type:
                ev = dict(r, type=ev_type, date=today.isoformat(), ai=r["rel"].get("ai"))
                result["events"].append(ev)
            if r["status"] == "시행예정":
                d = ymd(r["ef"])
                if d and d >= today:
                    left = (d - today).days
                    up = dict(r, dday=left)
                    result["upcoming"].append(up)
                    if left in cfg.get("reminder_days", [30, 7, 1]):
                        result["reminders"].append(up)
            else:
                result["watch"].append(r)
        log(f"{q}: {len(rows)}건 확인{' (최초 기준점 저장)' if first_time else ''}")

    # 2) 행정규칙(고시·훈령·예규): config에 정식 명칭으로 지정한 것만
    rule_cache = state.setdefault("last_rules", {})
    for item in cfg.get("admin_rules", []):
        if isinstance(item, str):
            item = {"name": item, "group": "", "note": "", "match": "contains"}
        name = item["name"]
        exact = None if item.get("match") == "contains" else name
        live = True
        try:
            rows = parse_admrul(src.admrul(rule_query(name) if exact else name), name, exact)
            rule_cache[name] = rows
        except Exception as e:
            result["errors"].append(f"고시 {name}: {e}")
            rows, live = rule_cache.get(name, []), False
        if live and not rows:
            result["errors"].append(f"고시 {name}: 조회 결과 없음 (명칭 확인 필요)")
        first_time = name not in state["admrul"]
        seen = state["admrul"].setdefault(name, [])
        new_keys = set()
        for r in rows:
            if live and r["key"] not in seen:
                seen.append(r["key"])
                if not first_time:
                    new_keys.add(r["key"])
                    result["admrul"].append(dict(r, date=today.isoformat(),
                                                 group=item.get("group", ""), note=item.get("note", "")))
        if rows:  # 현행 고시 목록 (발령일 최신 1건)
            cur = max(rows, key=lambda r: r["issued"])
            d = ymd(cur["issued"])
            result.setdefault("rules", []).append(dict(
                cur, group=item.get("group", ""), note=item.get("note", ""),
                ago=(today - d).days if d else None, new=cur["key"] in new_keys))

    # 3) 입법예고 (진행 중)
    try:
        rows = parse_prelegislation(src.prelegislation(), cfg.get("prelegislation_keywords", []))
    except Exception as e:
        rows = []
        result["errors"].append(f"입법예고: {e}")
    for r in rows:
        end = ymd(r["end"])
        if end and end < today:
            continue
        r["dday"] = (end - today).days if end else None
        result["preleg_open"].append(r)
        if r["key"] not in state["preleg"]:
            state["preleg"][r["key"]] = r["name"]
            result["preleg_new"].append(r)

    # 4) 부처 보도자료
    if cfg.get("news", {}).get("depts") and getattr(src, "news", None):
        try:
            items, nerr = src.news(cfg)
        except Exception as e:
            items, nerr = [], [f"보도자료: {e}"]
        result["news_errors"] = nerr
        store = state.setdefault("news", {})
        first_time = not store
        keep_days = cfg.get("news", {}).get("keep_days", 60)
        for x in items:
            if x["key"] in store:
                continue
            rel = rule_assess(cfg, {"name": "", "kind": ""}, x["title"] + "\n" + x["lead"])
            store[x["key"]] = dict(x, level=rel["level"], basis=rel["basis"],
                                   seen=today.isoformat(), new=not first_time)
        for k in list(store):  # 오래된 소식 정리
            d = ymd(store[k].get("date", ""))
            if d and (today - d).days > keep_days:
                del store[k]
        news = []
        for x in store.values():
            news.append(dict(x, new=x.get("new", False) and x.get("seen") == today.isoformat()))
        result["news"] = sorted(news, key=lambda x: (x.get("date", ""), x["key"]), reverse=True)

    result["upcoming"].sort(key=lambda x: x["dday"])
    result["preleg_open"].sort(key=lambda x: (x["dday"] is None, x["dday"] or 0))
    for ev in result["events"]:
        state["history"].append({k: ev.get(k) for k in
                                 ("date", "type", "name", "kind", "anc", "ef", "link", "group")}
                                | {"impact": ev["rel"]["level"], "basis": ev["rel"].get("basis", ""),
                                   "snip": ev["rel"].get("snip", "")[:200]})
    for r in result["admrul"]:
        state["history"].append({"date": r["date"], "type": "고시 개정", "name": r["name"],
                                 "kind": r["kind"], "anc": r["issued"], "ef": r["ef"],
                                 "link": r["link"], "group": "행정규칙", "impact": ""})
    state["last_run"] = dt.datetime.now(KST).isoformat(timespec="minutes")
    return result


# ---------------------------------------------------------------------------
# HTML (메일 / 대시보드 공용, 표 중심의 보고서 형식)
# ---------------------------------------------------------------------------
E = html.escape
TH = "border:1px solid #9aa3ad;background:#e9edf1;padding:6px 8px;font-weight:bold;text-align:center;white-space:nowrap"
TD = "border:1px solid #9aa3ad;padding:6px 8px;vertical-align:top"
TDC = TD + ";text-align:center;white-space:nowrap"
TABLE = "border-collapse:collapse;width:100%;font-size:13px;margin:4px 0 18px"
H2 = "font-size:15px;border-left:4px solid #1f3a5f;padding-left:8px;margin:22px 0 6px;color:#1f3a5f"
IMPACT_COLOR = {"높음": "#b42318", "보통": "#b54708", "낮음": "#1f3a5f", "해당없음": "#667085"}


def table(headers: list[str], rows: list[list[str]], widths: list[str] | None = None) -> str:
    if not rows:
        return f'<p style="font-size:13px;color:#555;margin:4px 0 18px">해당 없음</p>'
    ths = "".join(
        f'<th style="{TH}{";width:" + widths[i] if widths else ""}">{h}</th>'
        for i, h in enumerate(headers))
    trs = "".join("<tr>" + "".join(rows_i) + "</tr>" for rows_i in rows)
    return f'<table style="{TABLE}"><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>'


def td(x: str, center: bool = False) -> str:
    return f'<td style="{TDC if center else TD}">{x}</td>'


def link(text: str, url: str) -> str:
    return f'<a href="{E(url)}" style="color:#1f3a5f">{E(text)}</a>'


LEVEL_STYLE = {"관련": ("관련", "#b42318"), "검토": ("확인 필요", "#b54708"), "무관": ("무관", "#667085")}


def is_mine(x: dict) -> bool:
    return x.get("rel", {}).get("level", "검토") != "무관"


def level_badge(x: dict) -> str:
    rel = x.get("rel") or {}
    label, color = LEVEL_STYLE.get(rel.get("level", "검토"))
    ai = rel.get("ai")
    sub = f'<div style="font-size:11px;color:#555">영향도 {E(ai.get("영향도", ""))}</div>' if ai else ""
    return f'<b style="color:{color}">{label}</b>{sub}'


def event_detail(ev: dict) -> str:
    rel = ev.get("rel") or {}
    ai = rel.get("ai")
    head = '<div style="color:#555;margin-bottom:4px">오늘부터 시행됩니다.</div>' if ev["type"] == "시행 개시" else ""
    if ai:
        acts = "".join(f"<li>{E(a)}</li>" for a in ai.get("조치사항", []))
        return (head + f"{E(ai.get('요약', ''))}"
                f'<div style="color:#555;margin-top:4px">판단근거: {E(ai.get("판단근거", ""))}</div>'
                + (f'<div style="margin-top:4px">조치사항</div><ul style="margin:2px 0 0 18px;padding:0">{acts}</ul>' if acts else ""))
    snip = rel.get("snip") or ""
    body = E(snip[:300] + ("..." if len(snip) > 300 else "")) or "제개정이유는 원문에서 확인하십시오."
    return head + body + f'<div style="color:#555;margin-top:4px;font-size:12px">판단근거: {E(rel.get("basis", ""))}</div>'


def summary_counts(res: dict) -> list[tuple[str, int]]:
    ev = [e for e in res["events"] if is_mine(e)]
    return [("관련 개정 공포", sum(1 for e in ev if e["type"] != "시행 개시")),
            ("관련 시행 개시", sum(1 for e in ev if e["type"] == "시행 개시")),
            ("시행 임박", sum(1 for u in res["reminders"] if is_mine(u))),
            ("고시 개정", len(res["admrul"])),
            ("신규 입법예고", len(res["preleg_new"]))]


def build_mail(cfg: dict, res: dict, today: dt.date, demo: bool) -> tuple[str, str]:
    counts = summary_counts(res)
    total = sum(c for _, c in counts)
    day = f"{today:%Y-%m-%d}({WEEKDAY[today.weekday()]})"
    subject = f"{cfg.get('mail_subject_prefix', '[법령알리미]')} {day} " + (
        " / ".join(f"{k} {v}건" for k, v in counts if v) if total else "우리 사업장 관련 변경 없음")

    mine_ev = [e for e in res["events"] if is_mine(e)]
    mine_rem = [u for u in res["reminders"] if is_mine(u)]
    mine_up = [u for u in res["upcoming"] if is_mine(u)]
    other = {}  # 무관 분류: 공포 단위로 한 줄씩
    for x in res["events"] + res["upcoming"]:
        if not is_mine(x):
            other.setdefault(x["mst"], x)

    parts = []
    if demo:
        parts.append('<p style="background:#fff4e5;border:1px solid #f5c47a;padding:8px;font-size:13px">'
                     '이 메일은 동작 확인용 <b>가상의 예시 데이터</b>로 만든 미리보기입니다. 실제 개정 사항이 아닙니다.</p>')
    parts.append(f'<h1 style="font-size:18px;margin:0 0 4px">사업장 적용 법령 일일 점검</h1>'
                 f'<div style="font-size:12px;color:#555">점검일 {day} · 기준: {E(cfg.get("site_short", ""))}</div>')

    parts.append(f'<h2 style="{H2}">1. 점검 결과 요약</h2>')
    parts.append(table([k for k, _ in counts] + ["무관 분류"],
                       [[td(f"{v}건", True) for _, v in counts] + [td(f"{len(other)}건", True)]]))

    parts.append(f'<h2 style="{H2}">2. 우리 사업장 관련 개정·시행</h2>')
    parts.append(table(
        ["구분", "법령명", "공포일", "시행일", "관련도", "주요 내용 및 조치"],
        [[td(E(e["type"]), True), td(link(e["name"], e["link"]) + f'<div style="color:#555;font-size:12px">{E(e["kind"])} · {E(e["note"])}</div>'),
          td(fmt_date(e["anc"]), True), td(fmt_date(e["ef"]), True), td(level_badge(e), True), td(event_detail(e))]
         for e in mine_ev],
        ["70px", "190px", "80px", "80px", "64px", ""]))

    parts.append(f'<h2 style="{H2}">3. 시행 임박 (D-{"/D-".join(str(d) for d in cfg.get("reminder_days", []))})</h2>')
    parts.append(table(["D-day", "법령명", "시행일", "관련도", "주요 내용"],
                       [[td(f"D-{u['dday']}", True), td(link(u["name"], u["link"])), td(fmt_date(u["ef"]), True),
                         td(level_badge(u), True), td(event_detail(dict(u, type="")))] for u in mine_rem],
                       ["50px", "190px", "80px", "64px", ""]))

    parts.append(f'<h2 style="{H2}">4. 행정규칙(고시) 신규 발령·개정</h2>')
    parts.append(table(["종류", "행정규칙명", "발령일", "시행일", "소관"],
                       [[td(E(a["type"]), True), td(link(a["name"], a["link"])),
                         td(fmt_date(a["issued"]), True), td(fmt_date(a["ef"]), True), td(E(a["dept"]), True)]
                        for a in res["admrul"]]))

    parts.append(f'<h2 style="{H2}">5. 진행 중 입법예고 (의견제출 가능)</h2>')
    new_keys = {p["key"] for p in res["preleg_new"]}
    parts.append(table(["상태", "입법예고명", "소관", "예고기간", "마감"],
                       [[td("신규" if p["key"] in new_keys else "", True), td(link(p["name"], p["link"])),
                         td(E(p["dept"]), True), td(f'{fmt_date(p["start"])} ~ {fmt_date(p["end"])}', True),
                         td(f"D-{p['dday']}" if p["dday"] is not None else "-", True)] for p in res["preleg_open"]]))

    parts.append(f'<h2 style="{H2}">6. 우리 사업장 관련 시행 예정 법령</h2>')
    parts.append(table(["D-day", "법령명", "제개정구분", "시행일", "관련도", "판단근거"],
                       [[td(f"D-{u['dday']}", True), td(link(u["name"], u["link"])), td(E(u["kind"]), True),
                         td(fmt_date(u["ef"]), True), td(level_badge(u), True),
                         td(f'<span style="font-size:12px">{E(u["rel"].get("basis", ""))}</span>')] for u in mine_up]))

    if other and cfg.get("show_unrelated_list", True):
        parts.append(f'<h2 style="{H2};border-left-color:#98a2b3;color:#667085">참고. 우리 사업장 무관으로 분류된 개정</h2>'
                     '<div style="font-size:12px;color:#667085;margin-bottom:4px">분류가 틀렸다고 보이면 config.json의 키워드를 조정하십시오.</div>')
        parts.append(table(["법령명", "시행일", "분류 사유"],
                           [[td(link(o["name"], o["link"])), td(fmt_date(o["ef"]), True),
                             td(f'<span style="font-size:12px;color:#667085">{E(o["rel"].get("basis", ""))}</span>')]
                            for o in sorted(other.values(), key=lambda x: x["ef"])],
                           ["220px", "80px", ""]))

    if res["errors"]:
        parts.append(f'<h2 style="{H2}">조회 오류</h2><ul style="font-size:12px;color:#b42318">'
                     + "".join(f"<li>{E(x)}</li>" for x in res["errors"]) + "</ul>")

    dash = os.environ.get("DASHBOARD_URL")
    parts.append('<p style="font-size:11px;color:#777;border-top:1px solid #ccc;padding-top:8px;margin-top:20px">'
                 "출처: 국가법령정보센터 Open API, 국민참여입법센터 Open API. AI 분석은 참고용이며 "
                 "적용 여부는 반드시 법령 원문과 부칙(경과조치)으로 확인하십시오."
                 + (f"<br>대시보드: {link(dash, dash)}" if dash else "") + "</p>")
    body = ('<div style="font-family:\'Malgun Gothic\',\'맑은 고딕\',sans-serif;color:#222;max-width:900px">'
            + "".join(parts) + "</div>")
    return subject, body


def law_base(name: str) -> str:
    return re.sub(r"\s*(시행령|시행규칙)$", "", name)


def site_item(x: dict) -> dict:
    rel = x.get("rel") or {}
    out = {k: x.get(k, "") for k in ("name", "group", "kind", "anc", "ef", "dept", "note", "link", "status")}
    out["base"] = law_base(x["name"])
    for k in ("dday", "ago", "type"):
        if k in x:
            out[k] = x[k]
    out.update(level=rel.get("level", "검토"), basis=rel.get("basis", ""), snip=rel.get("snip", ""),
               method=rel.get("method", ""), ai=rel.get("ai"))
    return out


def build_site_data(cfg: dict, res: dict, state: dict, today: dt.date, demo: bool) -> dict:
    return {
        "demo": demo,
        "generated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "today": today.isoformat(),
        "site": cfg.get("site_short", ""),
        "author": cfg.get("author", ""),
        "law_count": len(cfg["laws"]),
        "rule_count": len(cfg.get("admin_rules", [])),
        "recent_days": cfg.get("recent_days", 60),
        "events": [site_item(e) for e in res["events"]],
        "upcoming": [site_item(u) for u in res["upcoming"]],
        "recent": [site_item(r) for r in sorted(res["recent"], key=lambda x: x["ago"])],
        "admrul": res["admrul"],
        "rules": sorted(res.get("rules", []), key=lambda r: r["issued"], reverse=True),
        "news": res.get("news", []),
        "preleg": [dict(p, new=p in res["preleg_new"]) for p in res["preleg_open"]],
        "watch": [{k: w.get(k, "") for k in ("name", "group", "kind", "anc", "ef", "dept", "note", "link")}
                  | {"base": law_base(w["name"])} for w in res["watch"]],
        "history": list(reversed(state["history"]))[:200],
        "errors": res["errors"],
        "keywords": {"include": len(cfg.get("relevance", {}).get("include", [])),
                     "exclude": len(cfg.get("relevance", {}).get("exclude", []))},
    }


def build_dashboard(cfg: dict, res: dict, state: dict, today: dt.date, demo: bool) -> str:
    _, mail_body = build_mail(cfg, res, today, demo)
    watch_rows = [[td(E(w["group"]), True), td(link(w["name"], w["link"])), td(E(w["kind"]), True),
                   td(fmt_date(w["anc"]), True), td(fmt_date(w["ef"]), True), td(f'<span style="font-size:12px">{E(w["dept"])}</span>'),
                   td(E(w["note"]))] for w in sorted(res["watch"], key=lambda x: (
                       x["group"] != "환경", x["name"].replace(" 시행령", "").replace(" 시행규칙", ""),
                       2 if x["name"].endswith("시행규칙") else 1 if x["name"].endswith("시행령") else 0))]
    hist = list(reversed(state["history"]))[:100]
    hist_rows = [[td(E(h["date"]), True), td(E(h["type"]), True),
                  td(link(h["name"], h["link"]) if h.get("link") else E(h["name"])),
                  td(E(h.get("kind") or ""), True), td(fmt_date(h.get("ef") or ""), True),
                  td(E(h.get("impact") or "-"), True)] for h in hist]
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>사업장 적용 법령 현황</title>
<style>
 body{{font-family:'Malgun Gothic','맑은 고딕',sans-serif;margin:0;background:#f4f6f8;color:#222}}
 header{{background:#1f3a5f;color:#fff;padding:14px 24px}}
 header h1{{font-size:18px;margin:0}} header div{{font-size:12px;opacity:.85;margin-top:3px}}
 main{{max-width:1100px;margin:0 auto;padding:16px 24px;background:#fff;min-height:100vh}}
 nav a{{margin-right:14px;font-size:13px;color:#1f3a5f}}
 input{{padding:6px 8px;width:260px;border:1px solid #9aa3ad;font-size:13px}}
</style></head><body>
<header><h1>사업장 적용 법령 현황</h1>
<div>최종 점검 {E(state.get("last_run") or "-")} · 평일 아침 자동 갱신</div></header>
<main>
<nav><a href="#today">오늘 점검 결과</a><a href="#watch">감시 법령 현황</a><a href="#history">변경 이력</a></nav>
<section id="today">{mail_body}</section>
<h2 id="watch" style="{H2}">감시 법령 현황 (현행)</h2>
<input id="q" placeholder="법령명 검색" oninput="f()">
<div id="w">{table(["분야", "법령명", "제개정구분", "공포일", "시행일", "소관", "비고"], watch_rows, ["56px", "300px", "76px", "84px", "84px", "160px", ""])}</div>
<h2 id="history" style="{H2}">변경 이력 (최근 100건)</h2>
{table(["감지일", "구분", "법령명", "제개정구분", "시행일", "관련도"], hist_rows)}
</main>
<script>
function f(){{var q=document.getElementById('q').value.trim();
document.querySelectorAll('#w tbody tr').forEach(function(r){{
r.style.display=!q||r.textContent.indexOf(q)>-1?'':'none';}});}}
</script></body></html>"""


# ---------------------------------------------------------------------------
# 메일 발송
# ---------------------------------------------------------------------------
def send_mail(subject: str, body: str) -> bool:
    host = os.environ.get("SMTP_HOST")
    to = [x.strip() for x in os.environ.get("MAIL_TO", "").split(",") if x.strip()]
    if not host or not to:
        log("SMTP_HOST 또는 MAIL_TO가 없어 메일을 보내지 않았습니다.")
        return False
    port = int(os.environ.get("SMTP_PORT", "587"))
    user, pw = os.environ.get("SMTP_USER", ""), os.environ.get("SMTP_PASS", "")
    sender = os.environ.get("MAIL_FROM") or user
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, sender, ", ".join(to)
    msg.attach(MIMEText(body, "html", "utf-8"))
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
            if user:
                s.login(user, pw)
            s.sendmail(sender, to, msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ctx)
            if user:
                s.login(user, pw)
            s.sendmail(sender, to, msg.as_string())
    log(f"메일 발송 완료: {', '.join(to)}")
    return True


# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="사업장 적용 법령 변경 알리미")
    ap.add_argument("--config", default=str(BASE / "config.json"))
    ap.add_argument("--state", default=str(BASE / "state" / "state.json"))
    ap.add_argument("--out", default=str(BASE / "docs"))
    ap.add_argument("--no-mail", action="store_true", help="메일 대신 미리보기 파일만 저장")
    ap.add_argument("--demo", action="store_true", help="예시 데이터로 미리보기 생성")
    ap.add_argument("--today", help="기준일 YYYY-MM-DD (시험용)")
    ap.add_argument("--once-per-day", action="store_true", help="오늘 이미 정상 갱신됐으면 건너뜀")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(KST).date()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    if args.demo:
        fx = BASE / "demo"
        tmp = Path(tempfile.mkdtemp())
        state_path = tmp / "state.json"
        state = load_state(state_path)
        log("예시 1일차: 기준점 저장")
        run_check(cfg, FixtureSource(fx / "day1"), state, today - dt.timedelta(days=3))
        demo_ai = json.loads((fx / "ai_demo.json").read_text(encoding="utf-8"))
        log("예시 2일차: 변경 감지")
        res = run_check(cfg, FixtureSource(fx / "day2"), state, today, demo_ai)
        shutil.rmtree(tmp, ignore_errors=True)
        out = BASE / "output"
        out.mkdir(exist_ok=True)
    else:
        law_oc = os.environ.get("LAW_OC")
        if not law_oc:
            log("LAW_OC 환경변수가 없습니다. README의 'API 신청' 항목을 확인하세요.")
            return 2
        state_path = Path(args.state)
        state = load_state(state_path)
        if args.once_per_day and state.get("last_ok_date") == today.isoformat():
            log("오늘은 이미 정상 갱신됨. 건너뜀")
            return 0
        res = run_check(cfg, LiveSource(law_oc, os.environ.get("LAWMAKING_OC")), state, today)
        if res.get("failed_laws", 0) >= len(cfg["laws"]):
            log("법령 조회가 전부 실패해 사이트와 기록을 그대로 둠 (다음 실행 때 재시도)")
            return 0
        if not res["errors"]:
            state["last_ok_date"] = today.isoformat()
        save_state(state_path, state)

    subject, body = build_mail(cfg, res, today, args.demo)
    site_json = json.dumps(build_site_data(cfg, res, state, today, args.demo), ensure_ascii=False, indent=0)
    (out / "data.json").write_text(site_json, encoding="utf-8")
    site_tpl = BASE / "site"
    if site_tpl.is_dir():  # 사이트 화면(index.html, 로고) 복사
        for f in site_tpl.iterdir():
            if f.is_file():
                shutil.copy(f, out / f.name)
        page = (out / "index.html").read_text(encoding="utf-8")
        embed = ('<script type="application/json" id="lw-data">'
                 + site_json.replace("</", "<\\/") + "</script>\n<script>\n{")
        page = page.replace("<script>\n{", embed, 1)
        (out / "index.html").write_text(page, encoding="utf-8")
    else:
        (out / "index.html").write_text(build_dashboard(cfg, res, state, today, args.demo), encoding="utf-8")
    preview = BASE / "output"
    preview.mkdir(exist_ok=True)
    (preview / "mail_preview.html").write_text(
        f"<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'><title>{E(subject)}</title></head>"
        f"<body style='margin:16px'><p style='font:13px sans-serif;color:#555'>제목: <b>{E(subject)}</b></p>{body}</body></html>",
        encoding="utf-8")
    log(f"제목: {subject}")

    has_change = any(v for _, v in summary_counts(res))
    if args.demo or args.no_mail:
        log(f"미리보기 저장: {preview / 'mail_preview.html'}")
    elif has_change or cfg.get("send_when_no_change", True):
        send_mail(subject, body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
