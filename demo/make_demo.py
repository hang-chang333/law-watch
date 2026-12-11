"""예시(가상) 데이터 생성기. 실제 API 응답의 태그 구조를 흉내 낸 XML을 만든다.
여기 나오는 개정 내용과 날짜는 모두 동작 확인용 가상 값이다."""
import json
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).parent
cfg = json.loads((HERE.parent / "config.json").read_text(encoding="utf-8"))
seq = [300000]


def nseq():
    seq[0] += 1
    return str(seq[0])


def law_row(name, status, anc, ef, kind="일부개정", dept="기후에너지환경부", mst=None):
    return dict(name=name, status=status, anc=anc, ef=ef, kind=kind, dept=dept, mst=mst or nseq())


def law_xml(rows):
    out = ["<LawSearch><target>eflaw</target><totalCnt>%d</totalCnt>" % len(rows)]
    for i, r in enumerate(rows, 1):
        out.append(
            f'<law id="{i}"><법령일련번호>{r["mst"]}</법령일련번호><현행연혁코드>{r["status"]}</현행연혁코드>'
            f'<법령명한글>{escape(r["name"])}</법령명한글><법령ID>{1000+i}</법령ID><공포일자>{r["anc"]}</공포일자>'
            f'<공포번호>{100+i}</공포번호><제개정구분명>{r["kind"]}</제개정구분명><소관부처명>{r["dept"]}</소관부처명>'
            f'<법령구분명>법률</법령구분명><시행일자>{r["ef"]}</시행일자></law>')
    out.append("</LawSearch>")
    return "".join(out)


base = {}
for item in cfg["laws"]:
    q = item["query"]
    dept = "고용노동부" if item["group"] == "안전보건" else "기후에너지환경부"
    if q == "위험물안전관리법":
        dept = "소방청"
    if q.endswith("규칙"):
        base[q] = [law_row(q, "현행", "20250701", "20250701", dept=dept)]
    else:
        base[q] = [law_row(q, "현행", "20250401", "20251001", dept=dept),
                   law_row(q + " 시행령", "현행", "20250630", "20251001", dept=dept),
                   law_row(q + " 시행규칙", "현행", "20250915", "20251001", dept=dept)]

day1 = {k: list(v) for k, v in base.items()}
day2 = {k: list(v) for k, v in base.items()}

# 시행예정 → 시행 개시 (물환경보전법 시행령)
water_new = law_row("물환경보전법 시행령", "시행예정", "20260610", "20261214", mst="410001")
day1["물환경보전법"].append(water_new)
day2["물환경보전법"] = [r for r in day2["물환경보전법"] if r["name"] != "물환경보전법 시행령"]
day2["물환경보전법"].append(dict(water_new, status="현행"))

# D-7, D-30 알림용 시행예정
chem = law_row("화학물질관리법 시행규칙", "시행예정", "20260620", "20261221", mst="410002")
waste = law_row("폐기물관리법 시행규칙", "시행예정", "20260713", "20270113", mst="410003")
for d in (day1, day2):
    d["화학물질관리법"].append(chem)
    d["폐기물관리법"].append(waste)

# 신규 개정 공포 2건
day2["대기환경보전법"].append(law_row("대기환경보전법 시행규칙", "시행예정", "20261211", "20270101", mst="420001"))
day2["산업안전보건기준에 관한 규칙"].append(
    law_row("산업안전보건기준에 관한 규칙", "현행", "20261211", "20261211", dept="고용노동부", mst="420002"))
day2["산업안전보건기준에 관한 규칙"] = [r for r in day2["산업안전보건기준에 관한 규칙"]
                                 if not (r["status"] == "현행" and r["mst"] != "420002")]


def adm_xml(rows):
    out = ["<AdmRulSearch>"]
    for i, r in enumerate(rows, 1):
        out.append(f'<admrul id="{i}"><행정규칙일련번호>{r[0]}</행정규칙일련번호><행정규칙명>{r[1]}</행정규칙명>'
                   f'<행정규칙종류>고시</행정규칙종류><발령일자>{r[2]}</발령일자><시행일자>{r[3]}</시행일자>'
                   f'<제개정구분명>일부개정</제개정구분명><소관부처명>기후에너지환경부</소관부처명></admrul>')
    return "".join(out) + "</AdmRulSearch>"


def preleg_xml(rows):
    out = ["<response><items>"]
    for r in rows:
        out.append(f"<item><ogLmPpSeq>{r[0]}</ogLmPpSeq><lsNm>{r[1]}</lsNm><lsClsNm>{r[2]}</lsClsNm>"
                   f"<asndOfiNm>{r[3]}</asndOfiNm><pntcNo>{r[4]}</pntcNo><stYd>{r[5]}</stYd><edYd>{r[6]}</edYd></item>")
    return "".join(out) + "</items></response>"


p1 = [("90001", "화학물질관리법 시행규칙 일부개정령(안) 입법예고", "부령", "기후에너지환경부", "기후에너지환경부공고제2026-900호", "2026-11-20", "2026-12-30"),
      ("90002", "주택법 시행령 일부개정령(안) 입법예고", "대통령령", "국토교통부", "국토교통부공고제2026-1000호", "2026-11-25", "2027-01-05")]
p2 = p1 + [("90003", "산업안전보건법 시행규칙 일부개정령(안) 입법예고", "부령", "고용노동부", "고용노동부공고제2026-500호", "2026-12-12", "2027-01-21")]

for day, laws, adm, pre in (("day1", day1, [("500001", "대기오염공정시험기준", "20250301", "20250301")], p1),
                            ("day2", day2, [("500001", "대기오염공정시험기준", "20250301", "20250301"),
                                            ("500002", "대기오염공정시험기준", "20261211", "20270101")], p2)):
    d = HERE / day
    d.mkdir(exist_ok=True)
    for q, rows in laws.items():
        (d / f"eflaw__{q}.xml").write_text(law_xml(rows), encoding="utf-8")
    (d / "admrul__대기오염공정시험기준.xml").write_text(adm_xml(adm), encoding="utf-8")
    (d / "prelegislation.xml").write_text(preleg_xml(pre), encoding="utf-8")

# 무관으로 걸러져야 할 가상 개정 2건 (1종 전용, 건설공사 비산먼지)
day2["대기환경보전법"].append(law_row("대기환경보전법 시행령", "시행예정", "20261211", "20270601", mst="420003"))
day2["대기환경보전법"].append(law_row("대기환경보전법 시행규칙", "시행예정", "20261211", "20270301", mst="420004"))
(HERE / "day2" / "eflaw__대기환경보전법.xml").write_text(law_xml(day2["대기환경보전법"]), encoding="utf-8")

details = {
    "410001": "물환경보전법 시행령 (예시) 제1종부터 제3종까지의 폐수배출시설 사업장은 수질오염방지시설 운영일지를 전자적으로 기록하도록 함.",
    "410002": "화학물질관리법 시행규칙 (예시) 유해화학물질 취급시설의 정기검사 주기를 정비하고 염산·황산 저장시설 점검 항목을 구체화함.",
    "410003": "폐기물관리법 시행규칙 (예시) 건설공사 현장에서 발생하는 건설폐기물의 임시보관 장소 기준을 정비함.",
    "420001": "대기환경보전법 시행규칙 (예시) 자가측정 결과 기록 보존 방식 개선.",
    "420002": "산업안전보건기준에 관한 규칙 (예시) 부식성 물질 취급 설비 덮개 및 국소배기 기준 정비.",
    "420003": "대기환경보전법 시행령 (예시) 제1종 사업장의 굴뚝 자동측정기기 부착 대상 배출구 범위를 확대함.",
    "420004": "대기환경보전법 시행규칙 (예시) 비산먼지 발생 신고대상 건설공사의 범위를 공동주택 외부 도장공사까지 확대함.",
}
for day in ("day1", "day2"):
    (HERE / day).mkdir(exist_ok=True)
    for mst, txt in details.items():
        (HERE / day / f"detail__{mst}.xml").write_text(
            f"<법령><제개정이유><제개정이유내용>{escape(txt)}</제개정이유내용></제개정이유></법령>", encoding="utf-8")

ai = {
    "420001": {"요약": "(예시) 대기오염물질 배출시설의 자가측정 결과 기록 보존 방식을 전자적 방식으로 일원화하고, 측정 주기 산정 기준을 정비하는 내용입니다.",
               "영향도": "높음",
               "판단근거": "(예시) 대기 2종 배출구 약 19개를 운영하며 분기별 자가측정을 하고 있어 기록 방식 변경이 직접 적용됩니다.",
               "조치사항": ["시행일(2027-01-01) 이전 자가측정 기록 보존 방식 점검", "측정대행업체에 변경 사항 공유", "1분기 자가측정 계획에 반영"]},
    "420002": {"요약": "(예시) 산·알칼리 등 부식성 물질 취급 설비의 덮개 및 국소배기 설치 기준을 구체화하는 내용입니다.",
               "영향도": "보통",
               "판단근거": "(예시) 염산 산세조와 황산 도금 공정이 해당될 수 있으나, 기존 설비가 기준을 충족하는지 확인이 필요합니다.",
               "조치사항": ["산세조·도금조 덮개 및 국소배기 현황 대조", "부족 시 2027년 안전투자 계획에 반영"]},
}
(HERE / "ai_demo.json").write_text(json.dumps(ai, ensure_ascii=False, indent=1), encoding="utf-8")
print("예시 데이터 생성 완료")
