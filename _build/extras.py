# -*- coding: utf-8 -*-
"""
VISIT ONE 확장 기능 (generate.py 에서 호출)
 1) 주간 리포트   /news/weekly/<YYYY-Www>/
 2) 정책·제도     /news/policy/  /news/policy/<id>/   (정책브리핑 정책뉴스 API, 공공누리 1유형만 본문 게재)
 3) 분양가 vs 주변 실거래가  (국토부 아파트 매매 실거래가 API, 카카오 좌표→법정동코드)
 4) 분양 소식 허브 /news/
"""
import os, re, json, time, glob, html as _html, datetime as dt, urllib.request, urllib.parse
import xml.etree.ElementTree as ET

G = None  # generate 모듈 (init 에서 주입)

def init(gen_module):
    global G
    G = gen_module

def _get(url, headers=None, timeout=40):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            print("retry", url.split("?")[0], e); time.sleep(2 + attempt * 3)
    return ""

def _load(name, default):
    try: return json.load(open(os.path.join(G.ROOT, "data", name), encoding="utf-8"))
    except Exception: return default

def _save(name, obj):
    json.dump(obj, open(os.path.join(G.ROOT, "data", name), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))

esc = lambda s: _html.escape("" if s is None else str(s), quote=True)

# ═════════════════════════ 3) 실거래가 ═════════════════════════
RTMS = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade"

def region_codes(all_h, geo):
    """단지 id → [시군구코드5, 법정동명] (카카오 coord2regioncode, 캐시)"""
    reg = _load("region.json", {})
    key = os.environ.get("KAKAO_REST_KEY")
    if key:
        for h in all_h:
            g = geo.get(h["id"])
            if not g or h["id"] in reg: continue
            u = "https://dapi.kakao.com/v2/local/geo/coord2regioncode.json?" + urllib.parse.urlencode({"x": g[1], "y": g[0]})
            t = _get(u, {"Authorization": "KakaoAK " + key})
            try:
                docs = json.loads(t).get("documents") or []
                b = next((d for d in docs if d.get("region_type") == "B"), None)
                if b: reg[h["id"]] = [b["code"][:5], b.get("region_3depth_name") or ""]
            except Exception: pass
            time.sleep(0.03)
        _save("region.json", reg)
    return reg

def fetch_trades(lawd, ym, cache, today):
    """한 달치 거래 (지난달 이전은 확정 → 캐시 재사용)"""
    k = f"{lawd}:{ym}"
    final = ym < (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y%m")
    if final and k in cache and (not cache[k] or len(cache[k][0]) >= 6): return cache[k]   # 이름·지번 없는 옛 형식이면 다시 받기
    key = os.environ.get("APPLYHOME_KEY")
    if not key: return cache.get(k, [])
    out, page = [], 1
    while True:
        t = _get(RTMS + "?" + urllib.parse.urlencode({"serviceKey": key, "LAWD_CD": lawd, "DEAL_YMD": ym, "numOfRows": 1000, "pageNo": page}))
        try: root = ET.fromstring(t)
        except Exception: break
        items = root.findall(".//item")
        for it in items:
            g = lambda n: (it.findtext(n) or "").strip()
            if g("cdealType") in ("O", "Y"): continue          # 해제 거래 제외
            try:
                out.append([g("umdNm"), round(float(g("excluUseAr") or 0), 1), int(g("dealAmount").replace(",", "") or 0), int(g("buildYear") or 0), g("aptNm"), g("jibun")])
            except Exception: pass
        total = int(root.findtext(".//totalCount") or 0)
        if page * 1000 >= total or not items: break
        page += 1
    cache[k] = out
    time.sleep(0.05)
    return out

def market_compare(all_h, geo, today):
    """대상 단지(아파트, 최근 공고)에 h['mkt'] = [{label, excl, price, avg, n, lo, hi, scope, new_avg, new_n}] 설정"""
    targets = [h for h in all_h if h["cat"] in ("A", "R", "T") and h["types"] and
               (G.status(h)[0] != "마감" or (G.d(h["notice"]) and G.d(h["notice"]) >= today - dt.timedelta(days=120)))]
    if not targets: return
    reg = region_codes(targets, geo)
    cache = _load("trades.json", {})
    months = [(today.replace(day=1) - dt.timedelta(days=31 * i)).strftime("%Y%m") for i in range(12)]
    by_lawd = {}
    for h in targets:
        r = reg.get(h["id"])
        if r: by_lawd.setdefault(r[0], []).append(h)
    for lawd, hs in by_lawd.items():
        trades = []
        for ym in months: trades += [tr + [ym] for tr in fetch_trades(lawd, ym, cache, today)]
        for h in hs:
            dong = reg[h["id"]][1]
            rows = []
            for t in h["types"]:
                if not t["excl"] or not t["price"]: continue
                near = lambda tr: abs(tr[1] - t["excl"]) <= 5
                same = [tr for tr in trades if near(tr) and tr[0] == dong]
                scope = f"{dong} 같은 면적대" if len(same) >= 3 else ""
                if not scope:
                    same = [tr for tr in trades if near(tr)]
                    scope = "같은 시·군·구 같은 면적대"
                if len(same) < 3: continue
                ps = sorted(tr[2] for tr in same)
                new = [tr[2] for tr in same if tr[3] and tr[3] >= today.year - 10]
                rows.append(dict(label=t["label"], excl=t["excl"], price=t["price"], avg=int(sum(ps) / len(ps)), n=len(ps),
                                 lo=ps[0], hi=ps[-1], scope=scope, new_avg=int(sum(new) / len(new)) if len(new) >= 3 else 0, new_n=len(new)))
            # 같은 전용 59/84 등 중복 타입은 대표 1개만 (최고가 기준)
            uniq = {}
            for r_ in rows:
                k = int(r_["excl"])
                if k not in uniq or r_["price"] > uniq[k]["price"]: uniq[k] = r_
            if uniq: h["mkt"] = sorted(uniq.values(), key=lambda x: x["excl"])
            try: near_apts(h, dong, trades, today)
            except Exception as e: print("near error", h["id"], e)
    save_apt_geo()
    # 오래된 캐시 정리(13개월 이전)
    keep = set(months)
    cache = {k: v for k, v in cache.items() if k.split(":")[1] in keep}
    _save("trades.json", cache)

APT_GEO = {}
def _apt_geo_load():
    if not APT_GEO: APT_GEO.update(_load("apt_geo.json", {}))
    return APT_GEO

def _dist_km(a, b):
    import math
    dy = (a[0] - b[0]) * 111.0; dx = (a[1] - b[1]) * 111.0 * math.cos(math.radians(a[0]))
    return (dx * dx + dy * dy) ** 0.5

def near_apts(h, dong, trades, today):
    """같은 동·같은 면적대(±5㎡)로 거래된 주변 아파트 → h['near'] = [{n,y,x,by,a,c,ex,ld}] (지도 표시용)"""
    g0 = (G.GEO.get(h["id"]) if hasattr(G, "GEO") else None)
    if not g0: return
    sizes = [t["excl"] for t in h["types"] if t.get("excl")]
    if not sizes: return
    apts = {}
    for tr in trades:
        if len(tr) < 7 or tr[0] != dong or not tr[4]: continue
        ex = min(sizes, key=lambda s_: abs(s_ - tr[1]))
        if abs(ex - tr[1]) > 5: continue
        k = f"{tr[0]}|{tr[5]}|{tr[4]}"
        a = apts.setdefault(k, {"n": tr[4], "j": tr[5], "by": tr[3], "p": {}, "ld": ""})
        a["p"].setdefault(round(ex), []).append(tr[2])
        if tr[6] > a["ld"]: a["ld"] = tr[6]
    if not apts: return
    geo = _apt_geo_load(); key = os.environ.get("KAKAO_REST_KEY")
    pre = " ".join((h["addr"] or "").split()[:2])
    out = []
    for k, a in sorted(apts.items(), key=lambda kv: -sum(len(v) for v in kv[1]["p"].values()))[:40]:
        gk = f"{pre}|{k}"
        if gk not in geo and key:
            hit = None
            for q, kind in ((f"{pre} {dong} {a['j']}", "address"), (f"{pre} {a['n']}", "keyword")):
                if not q.strip() or (kind == "address" and not a["j"]): continue
                u = f"https://dapi.kakao.com/v2/local/search/{kind}.json?" + urllib.parse.urlencode({"query": q, "size": 1})
                try:
                    docs = json.loads(_get(u, {"Authorization": "KakaoAK " + key})).get("documents") or []
                    if docs: hit = [round(float(docs[0]["y"]), 6), round(float(docs[0]["x"]), 6)]; break
                except Exception: pass
            geo[gk] = hit; time.sleep(0.03)
        pt = geo.get(gk)
        if not pt or _dist_km(pt, g0) > 3: continue
        ex, ps = max(a["p"].items(), key=lambda kv: len(kv[1]))
        out.append({"n": a["n"], "y": pt[0], "x": pt[1], "by": a["by"], "ex": ex, "a": int(sum(ps) / len(ps)), "c": len(ps),
                    "nw": 1 if a["by"] and a["by"] >= today.year - 10 else 0, "ld": a["ld"]})
    if out: h["near"] = out[:30]

def save_apt_geo():
    if APT_GEO: _save("apt_geo.json", APT_GEO)

def mkt_box(h):
    rows = h.get("mkt") or []
    if not rows: return ""
    won = G.won
    trs = ""
    for r in rows:
        diff = r["price"] - (r["new_avg"] or r["avg"])
        base = r["new_avg"] or r["avg"]
        pct = diff / base * 100 if base else 0
        tag = (f'<span class="mk-lo">주변 시세보다 약 {won(abs(diff))} 낮음</span>' if pct <= -3 else
               f'<span class="mk-hi">주변 시세보다 약 {won(abs(diff))} 높음</span>' if pct >= 3 else '<span class="mk-eq">주변 시세와 비슷</span>')
        if not r["new_avg"] and pct >= 3: tag += '<small>신축 거래 없음 · 구축 위주 비교라 차이가 크게 보일 수 있음</small>'
        trs += (f'<tr><td><b>{esc(r["label"])}</b><small>{r["excl"]:.0f}㎡</small></td><td class="pr">{won(r["price"])}</td>'
                f'<td>{won(r["avg"])}<small>{r["n"]}건 · {won(r["lo"])}~{won(r["hi"])}</small></td>'
                f'<td>{won(r["new_avg"]) + f"<small>{r["new_n"]}건</small>" if r["new_avg"] else "-"}</td><td>{tag}</td></tr>')
    scope = rows[0]["scope"]
    return (f'<h2>분양가 vs 주변 실거래가</h2><p class="muted">최근 12개월 국토교통부 아파트 매매 실거래가 중 <b>{esc(scope)}</b>(전용 ±5㎡) 거래와 비교했습니다. '
            f'신축 기준은 준공 10년 이내 아파트입니다.</p><div class="tw"><table class="tbl dt mk"><thead><tr><th>타입</th><th>최고 분양가</th>'
            f'<th>주변 평균 실거래가</th><th>신축(10년 이내) 평균</th><th>비교</th></tr></thead><tbody>{trs}</tbody></table></div>'
            + ('<p><a class="onmap" href="#dmap">위치 지도에서 주변 아파트 시세 보기 →</a></p>' if h.get("near") else "")
            + f'<p class="muted">※ 실거래가는 층·향·연식에 따라 차이가 크며, 분양가는 타입별 최고가 기준입니다. 단순 참고용으로만 활용하세요. 출처: 국토교통부 실거래가 공개시스템(공공데이터)</p>')

# ═════════════════════════ 2) 정책·제도 ═════════════════════════
POLICY = "https://apis.data.go.kr/1371000/policyNewsService2/policyNewsList2"
POL_MIN = ("국토교통부", "금융위원회", "기획재정부", "재정경제부", "행정안전부", "국무조정실")
POL_RE = re.compile(r"주택|청약|분양|부동산|아파트|전세|월세|임대주택|택지|재건축|재개발|신도시|주거|주담대|주택담보|DSR|LTV|공공주택|정비사업|집값|입주")

def fetch_policy(today):
    db = _load("policy.json", {})
    key = os.environ.get("APPLYHOME_KEY")
    if key:
        for back in (0, 3, 6):    # 최근 9일 (API는 한 번에 3일까지)
            e = today - dt.timedelta(days=back); s = e - dt.timedelta(days=2)
            t = _get(POLICY + "?" + urllib.parse.urlencode({"serviceKey": key, "startDate": s.strftime("%Y%m%d"), "endDate": e.strftime("%Y%m%d")}))
            try: root = ET.fromstring(t)
            except Exception: continue
            for it in root.iter("NewsItem"):
                g = lambda n: (it.findtext(n) or "").strip()
                nid, title, mins = g("NewsItemId"), g("Title"), g("MinisterCode")
                if not nid or nid in db: continue
                text = title + " " + g("SubTitle1")
                if not any(m in mins for m in POL_MIN) or not POL_RE.search(text): continue
                m = re.match(r"(\d{2})/(\d{2})/(\d{4})", g("ApproveDate"))
                date = f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else today.isoformat()
                db[nid] = dict(id=nid, title=title, sub=g("SubTitle1"), body=g("DataContents"), min=mins, date=date,
                               url=g("OriginalUrl"), kogl=g("KoglType"))
            time.sleep(0.2)
        # 최근 400건만 유지
        db = dict(sorted(db.items(), key=lambda kv: kv[1]["date"], reverse=True)[:400])
        _save("policy.json", db)
    return sorted([x for x in db.values() if POL_RE.search(x["title"] + " " + (x.get("sub") or "")) and not (re.search(r"산업단지|산단", x["title"]) and not re.search(r"주택|아파트|분양|주거", x["title"]))], key=lambda x: (x["date"], x["id"]), reverse=True)

def clean_body(htm):
    htm = re.sub(r"(?is)<(script|style|iframe)[^>]*>.*?</\1>", "", htm or "")
    htm = re.sub(r"(?is)<img[^>]*>", "", htm)
    htm = re.sub(r"(?is)<(?!/?(p|br|b|strong|ul|ol|li|table|tr|td|th|thead|tbody|h3|h4)\b)[^>]+>", "", htm)
    htm = re.sub(r'(?i)\s(style|class|id|width|height|align)="[^"]*"', "", htm)
    htm = re.sub(r"(<br\s*/?>\s*){2,}", "<br>", htm)
    return htm.strip()

def plain(htm, n=160):
    t = re.sub(r"<[^>]+>", " ", htm or ""); t = _html.unescape(re.sub(r"\s+", " ", t)).strip()
    return t[:n] + ("…" if len(t) > n else "")

def related_danji(text, all_h):
    """기사 본문에 나온 지역(시군구)과 같은 지역의 진행중 단지 몇 곳"""
    hits = []
    for h in all_h:
        if G.status(h)[0] == "마감": continue
        parts = h["addr"].split()
        sgg = parts[1] if len(parts) > 1 else ""
        key = re.sub(r"(시|군|구)$", "", sgg)
        if len(key) >= 2 and key in text: hits.append(h)
    return hits[:4]

def policy_pages(items, all_h, updated):
    paths = []
    sub = "/news/policy/"
    lis = "".join(f'<li><a href="{sub}{p["id"]}/"><small class="nd">{p["date"]} · {esc(p["min"])}</small><b>{esc(p["title"])}</b><span>{esc(plain(p["sub"] or p["body"], 120))}</span></a></li>' for p in items[:120])
    body = (f'<header class="ph"><p class="cat">POLICY</p><h1>정책·제도 소식</h1><p class="lead">청약·분양·주택 공급·대출 등 부동산 관련 정부 정책 소식을 정책브리핑에서 매일 모아 정리합니다.</p></header>'
            f'<ul class="gl">{lis or "<li class=none>아직 수집된 소식이 없습니다.</li>"}</ul>'
            f'<p class="muted">출처: 대한민국 정책브리핑(www.korea.kr) · 공공누리 제1유형(출처표시) · 데이터 기준일 {updated}</p>')
    paths.append(G.page(G.ROOT, sub, "정책·제도 소식 · 청약·분양·주택 정책", "청약 제도, 주택 공급, 대출 규제 등 부동산 관련 정부 정책 소식을 매일 정리합니다. 출처 정책브리핑.",
                        body, [("분양 소식", "/news/"), ("정책·제도", sub)], [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "정책·제도 소식", "url": G.SITE + sub}], og_type="website", updated=updated))
    for p in items[:150]:
        path = f"{sub}{p['id']}/"
        full = p.get("kogl") in ("1", "제1유형")   # 1유형(출처표시)만 본문 게재
        rel = related_danji(p["title"] + " " + plain(p["body"], 3000), all_h)
        relh = ('<h2>관련 지역 분양 단지</h2><ul class="drs">' + "".join(G.row(h) for h in rel) + "</ul>") if rel else ""
        content = clean_body(p["body"]) if full else f'<p>{esc(plain(p["body"], 400))}</p>'
        body = (f'<article class="guide"><p class="cat">정책·제도 · {esc(p["min"])}</p><h1>{esc(p["title"])}</h1>'
                f'<p class="upd" style="margin:0 0 6px">{p["date"]} · 출처 정책브리핑</p>'
                + (f'<p class="lead">{clean_body(p["sub"])}</p>' if p["sub"] else "")
                + f'<div class="polbody">{content}</div>'
                f'<p class="src muted">이 글은 대한민국 정책브리핑(www.korea.kr)의 기사를 공공누리 제1유형(출처표시)에 따라 게재했습니다. '
                f'<a href="{esc(p["url"])}" target="_blank" rel="noopener">원문 보기 →</a></p>{relh}'
                f'<nav class="pn"><a href="{sub}">← 정책·제도 목록</a><span></span><a href="/bunyang/">전국 분양정보 →</a></nav></article>')
        ld = [{"@context": "https://schema.org", "@type": "NewsArticle", "headline": p["title"][:110], "datePublished": p["date"], "inLanguage": "ko-KR",
               "isBasedOn": p["url"], "publisher": {"@type": "Organization", "name": "VISIT ONE"}, "sourceOrganization": {"@type": "GovernmentOrganization", "name": p["min"] or "대한민국 정부"}}]
        paths.append(G.page(G.ROOT, path, p["title"], plain(p["sub"] or p["body"], 150), body,
                            [("분양 소식", "/news/"), ("정책·제도", sub), (p["title"][:20], path)], ld, updated=updated))
    return paths

# ═════════════════════════ 1) 주간 리포트 ═════════════════════════
def week_info(today):
    mon = today - dt.timedelta(days=today.weekday())
    y, w, _ = mon.isocalendar()
    nth = (mon.day - 1) // 7
    return mon, f"{y}-W{w:02d}", f"{mon.month}월 {('첫째','둘째','셋째','넷째','다섯째')[nth]} 주"

def weekly_report(all_h, policy, updated):
    today = G.TODAY
    mon, wid, wname = week_info(today)
    sun = mon + dt.timedelta(days=6)
    pmon, psun = mon - dt.timedelta(days=7), mon - dt.timedelta(days=1)
    inweek = lambda s, a, b: G.d(s) and a <= G.d(s) <= b
    rcpt = sorted([h for h in all_h if inweek(h["sp_b"] or h["r_b"], mon, sun)], key=lambda h: h["sp_b"] or h["r_b"])
    wins = sorted([h for h in all_h if inweek(h["win"], mon, sun)], key=lambda h: h["win"])
    newn = sorted([h for h in all_h if inweek(h["notice"], pmon, sun) and h["cat"] != "R"], key=lambda h: h["notice"], reverse=True)
    remain = [h for h in rcpt if h["cat"] == "R"]
    top = sorted([h for h in all_h if h.get("rate_all") and inweek(h["r_b"] or h["sp_b"], pmon - dt.timedelta(days=14), psun)],
                 key=lambda h: h["rate_all"], reverse=True)[:10]
    pol = [p for p in policy if G.d(p["date"]) and G.d(p["date"]) >= pmon][:5]
    sido = {}
    for h in rcpt: sido[h["sido"]] = sido.get(h["sido"], 0) + 1
    sido_txt = ", ".join(f"{k} {v}곳" for k, v in sorted(sido.items(), key=lambda kv: -kv[1])[:4])
    title = f"{mon.year}년 {wname} 청약 일정 총정리 — 접수 {len(rcpt)}곳 · 당첨 발표 {len(wins)}곳"
    lead = (f"{mon.month}월 {mon.day}일부터 {sun.month}월 {sun.day}일까지 청약 접수가 시작되는 단지는 {len(rcpt)}곳"
            + (f"({sido_txt})" if sido_txt else "") + f"이고, 당첨자 발표는 {len(wins)}곳입니다."
            + (f" 지난주 청약 결과 가장 경쟁이 치열했던 곳은 {top[0]['name']}({G.cr_txt(top[0]['rate_all'])})입니다." if top else ""))
    def tbl(hs, cols):
        if not hs: return '<p class="none">해당 단지가 없습니다.</p>'
        th = "".join(f"<th>{c[0]}</th>" for c in cols)
        tr = "".join("<tr>" + "".join(f"<td>{c[1](h)}</td>" for c in cols) + "</tr>" for h in hs)
        return f'<div class="tw"><table class="tbl dt"><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'
    link = lambda h: f'<a href="/danji/{h["id"]}/"><b>{esc(h["name"])}</b></a>'
    c_rcpt = [("단지", link), ("지역", lambda h: esc(h["sido"])), ("유형", lambda h: esc(G.cat_label(h))), ("접수", lambda h: G.kdate(h["sp_b"] or h["r_b"])),
              ("세대", lambda h: f'{h["units"]:,}'), ("분양가", lambda h: esc(G.price_range(h)) or "-")]
    c_win = [("단지", link), ("지역", lambda h: esc(h["sido"])), ("발표", lambda h: G.kdate(h["win"])), ("계약", lambda h: G.kdate(h["c_b"]))]
    c_top = [("순위", lambda h: str(top.index(h) + 1)), ("단지", link), ("지역", lambda h: esc(h["sido"])), ("경쟁률", lambda h: f'<b class="crt">{G.cr_txt(h["rate_all"])}</b>')]
    c_new = [("단지", link), ("지역", lambda h: esc(h["sido"])), ("공고일", lambda h: G.kdate(h["notice"])), ("접수", lambda h: G.kdate(h["sp_b"] or h["r_b"]))]
    polh = ("".join(f'<li><a href="/news/policy/{p["id"]}/">{esc(p["title"])}</a> <small>{p["date"]} · {esc(p["min"])}</small></li>' for p in pol))
    body = (f'<article class="guide weekly"><p class="cat">WEEKLY REPORT · {wid}</p><h1>{esc(title)}</h1>'
            f'<p class="upd" style="margin:0 0 6px">{mon.isoformat()} ~ {sun.isoformat()} · VISIT ONE 데이터팀 · 업데이트 {updated}</p>'
            f'<p class="lead">{esc(lead)}</p>'
            f'<div class="wk-kpi"><div><b>{len(rcpt)}</b><small>이번 주 청약 접수</small></div><div><b>{len(wins)}</b><small>당첨 발표</small></div>'
            f'<div><b>{len(remain)}</b><small>무순위·잔여</small></div><div><b>{len(newn)}</b><small>새 입주자모집공고</small></div></div>'
            f'<h2>이번 주 청약 접수</h2>{tbl(rcpt, c_rcpt)}'
            f'<h2>이번 주 당첨자 발표</h2>{tbl(wins, c_win)}'
            f'<h2>무순위·잔여세대 (줍줍)</h2>{tbl(remain, c_rcpt)}'
            f'<h2>지난 청약 경쟁률 TOP 10</h2>{tbl(top, c_top)}'
            f'<h2>새로 나온 입주자모집공고</h2>{tbl(newn[:15], c_new)}'
            + (f'<h2>이번 주 정책·제도</h2><ul class="wk-pol">{polh}</ul>' if pol else "")
            + f'<p class="muted src">자료: 한국부동산원 청약홈 공공데이터, 대한민국 정책브리핑. 실제 청약 전에는 반드시 입주자모집공고를 확인하세요.</p>'
            f'<nav class="pn"><a href="/news/weekly/">← 주간 리포트 목록</a><span></span><a href="/calendar/">청약캘린더 →</a></nav></article>')
    path = f"/news/weekly/{wid}/"
    ld = [{"@context": "https://schema.org", "@type": "Article", "headline": title, "datePublished": mon.isoformat(), "dateModified": updated,
           "inLanguage": "ko-KR", "author": {"@type": "Organization", "name": "VISIT ONE"}, "publisher": {"@type": "Organization", "name": "VISIT ONE"}}]
    G.page(G.ROOT, path, title, esc(lead)[:150], body, [("분양 소식", "/news/"), ("주간 리포트", "/news/weekly/"), (wname, path)], ld, updated=updated)
    # 목록 메타 저장
    idx = _load("weekly.json", {})
    idx[wid] = dict(id=wid, title=title, lead=lead, date=mon.isoformat())
    _save("weekly.json", idx)
    reps = sorted(idx.values(), key=lambda x: x["id"], reverse=True)
    lis = "".join(f'<li><a href="/news/weekly/{r["id"]}/"><small class="nd">{r["date"]} 주간</small><b>{esc(r["title"])}</b><span>{esc(r["lead"][:120])}</span></a></li>' for r in reps)
    G.page(G.ROOT, "/news/weekly/", "주간 청약 리포트", "매주 청약 일정, 당첨 발표, 경쟁률 TOP, 무순위 줍줍, 새 공고를 데이터로 정리하는 VISIT ONE 주간 리포트.",
           f'<header class="ph"><p class="cat">WEEKLY</p><h1>주간 청약 리포트</h1><p class="lead">매주 월요일, 그 주의 청약 일정과 지난 청약 결과를 청약홈 데이터로 정리합니다.</p></header><ul class="gl">{lis}</ul>',
           [("분양 소식", "/news/"), ("주간 리포트", "/news/weekly/")], [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "주간 청약 리포트", "url": G.SITE + "/news/weekly/"}], og_type="website", updated=updated)
    return [("/news/weekly/", "0.8", "weekly")] + [(f"/news/weekly/{r['id']}/", "0.7", "weekly") for r in reps], reps

# ═════════════════════════ 4) 분양 소식 허브 ═════════════════════════
def news_hub(reps, policy, updated, news=None):
    own = []
    for f in glob.glob(os.path.join(G.ROOT, "news", "*", "index.html")):
        slug = f.split(os.sep)[-2]
        if slug in ("weekly", "policy", "press"): continue
        s = open(f, encoding="utf-8").read()
        t = re.search(r"<h1>(.*?)</h1>", s); dte = re.search(r'"datePublished":\s*"([^"]+)"', s); ds = re.search(r'<meta name="description" content="([^"]*)"', s)
        if t: own.append(dict(slug=slug, title=_html.unescape(re.sub("<[^>]+>", "", t.group(1))), date=(dte.group(1) if dte else ""), desc=_html.unescape(ds.group(1)) if ds else ""))
    for f in glob.glob(os.path.join(G.ROOT, "guide", "*", "index.html")):
        s = open(f, encoding="utf-8").read()
        t = re.search(r"<h1>(.*?)</h1>", s); dte = re.search(r'"datePublished":\s*"([^"]+)"', s); ds = re.search(r'<meta name="description" content="([^"]*)"', s)
        if t: own.append(dict(slug=f.split(os.sep)[-2], title=_html.unescape(re.sub("<[^>]+>", "", t.group(1))), date=(dte.group(1) if dte else ""), desc=_html.unescape(ds.group(1)) if ds else "", guide=True))
    own.sort(key=lambda x: x["date"], reverse=True)
    w = "".join(f'<li><a href="/news/weekly/{r["id"]}/"><small class="nd">주간 리포트 · {r["date"]}</small><b>{esc(r["title"])}</b><span>{esc(r["lead"][:110])}</span></a></li>' for r in reps[:4])
    p = "".join(f'<li><a href="/news/policy/{x["id"]}/"><small class="nd">정책·제도 · {x["date"]} · {esc(x["min"])}</small><b>{esc(x["title"])}</b><span>{esc(plain(x["sub"] or x["body"], 110))}</span></a></li>' for x in policy[:8])
    o = "".join(f'<li><a href="/{"guide" if x.get("guide") else "news"}/{x["slug"]}/"><small class="nd">{"청약 가이드" if x.get("guide") else "VISIT ONE"} · {x["date"]}</small><b>{esc(x["title"])}</b><span>{esc(x["desc"][:110])}</span></a></li>' for x in own)
    nw = "".join(f'<li><a href="{esc(x["url"])}" target="_blank" rel="noopener nofollow"><small class="nd">분양 뉴스 · {esc(x["src"])} · {esc(x["date"][:10])}</small><b>{esc(x["title"])}</b><span>{esc(x["desc"][:110])}</span></a></li>' for x in (news or [])[:6])
    body = (f'<header class="ph"><p class="cat">NEWS</p><h1>분양 소식</h1><p class="lead">매주 청약 리포트와 부동산 정책·제도 변화를 한곳에서 확인하세요. 매일 자동으로 업데이트됩니다.</p></header>'
            f'<h2 class="nh">주간 청약 리포트 <a href="/news/weekly/">전체 보기 →</a></h2><ul class="gl">{w}</ul>'
            + (f'<h2 class="nh">분양 뉴스 <a href="/news/press/">전체 보기 →</a></h2><ul class="gl">{nw}</ul>' if nw else "")
            + f'<h2 class="nh">정책·제도 <a href="/news/policy/">전체 보기 →</a></h2><ul class="gl">{p or "<li class=none>수집 중입니다.</li>"}</ul>'
            + (f'<h2 class="nh">VISIT ONE 소식 <a href="/guide/">가이드 전체 →</a></h2><ul class="gl">{o}</ul>' if o else ""))
    G.page(G.ROOT, "/news/", "분양 소식 · 주간 청약 리포트 · 정책·제도", "매주 청약 일정 리포트와 청약·분양·주택 정책 소식을 매일 업데이트합니다. 비지트원 VISIT ONE 분양 소식.",
           body, [("분양 소식", "/news/")], [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "분양 소식", "url": G.SITE + "/news/"}], og_type="website", updated=updated)
    return [("/news/", "0.8", "daily")]

# ═════════════════════════ 실행 ═════════════════════════
def run(all_h, geo, updated):
    out = []
    policy = []
    try: policy = fetch_policy(G.TODAY)
    except Exception as e: print("policy error", e)
    try: out += policy_pages(policy, all_h, updated)
    except Exception as e: print("policy pages error", e)
    reps = []
    try:
        w, reps = weekly_report(all_h, policy, updated); out += w
    except Exception as e: print("weekly error", e)
    news = []
    try:
        pp, news = press_page(PRESS_DB, all_h, updated); out += pp
    except Exception as e: print("press error", e)
    try: out += news_hub(reps, policy, updated, news)
    except Exception as e: print("hub error", e)
    try: out += keyword_pages(all_h, updated)
    except Exception as e:
        import traceback; traceback.print_exc()
    try: out += calc_page(all_h, updated)
    except Exception:
        import traceback; traceback.print_exc()
    try: out += recommend_page(updated)
    except Exception:
        import traceback; traceback.print_exc()
    try: llms_txt(all_h, updated, policy, reps)
    except Exception as e: print("llms error", e)
    return [x if isinstance(x, tuple) else (x, "0.6", "monthly") for x in out]

def _meta(path):
    try: t = open(path, encoding="utf-8").read()
    except Exception: return None
    ti = re.search(r"<title>(.*?)</title>", t, re.S); de = re.search(r'<meta name="description" content="([^"]*)"', t)
    if not ti: return None
    return _html.unescape(ti.group(1).split(" | ")[0].strip()), _html.unescape(de.group(1)) if de else ""

def llms_txt(all_h, updated, policy=None, reps=None):
    """AI 검색(GEO)용 /llms.txt, /llms-full.txt 를 매 실행마다 최신 데이터로 생성"""
    S = G.SITE
    live = [h for h in all_h if G.status(h)[0] != "마감"]
    live.sort(key=lambda h: (h["sp_b"] or h["r_b"] or "9"))
    L = ["# VISIT ONE 비지트원", "",
         "> 전국 아파트·오피스텔·무순위·민간임대 분양정보와 청약 일정, 분양가, 경쟁률, 당첨 가점, 분양권 프리미엄, 주변 실거래가 비교를 매일 자동으로 정리하는 분양·청약 정보 플랫폼입니다. 데이터 출처는 한국부동산원 청약홈·국토교통부 실거래가 공개 API(공공데이터)이며, VISIT ONE은 개별 단지의 사업주체나 분양대행사가 아닙니다.",
         "", f"기준일: {updated} · 하루 2회(06시·12시 KST) 자동 업데이트 · 운영: 제이에이치기획(대표 하진훈) · shop0448@gmail.com", "",
         "## 주요 페이지", "",
         f"- [전국 분양정보]({S}/bunyang/): 지역·유형·청약 상태별 분양 단지 목록 ({len(all_h)}개 단지, 진행 중 {len(live)}개)",
         f"- [청약캘린더]({S}/calendar/): 이번 달·다음 달 청약 접수, 당첨 발표, 계약 일정",
         f"- [분양맵]({S}/map/): 전국 분양 단지를 지도에서 확인",
         f"- [무순위·잔여세대]({S}/remain/): 무순위(줍줍)·잔여세대 공고",
         f"- [분양 뉴스]({S}/news/press/): 분양·청약 관련 언론 보도 모음",
         f"- [정책·제도]({S}/news/policy/): 청약·주택 관련 정부 정책 소식(정책브리핑)",
         f"- [주간 청약 리포트]({S}/news/weekly/): 주간 일정·경쟁률 TOP·무순위 정리",
         f"- [청약 가점 계산기]({S}/{_q('청약가점계산기')}/): 내 가점(84점 만점) 계산 + 그 점수로 당첨이 나왔던 최근 단지 찾기",
         f"- [청약·분양 가이드]({S}/guide/): 1순위 조건, 가점 계산, 특별공급, 분양 대금, 당첨 후 절차",
         f"- [부동산 용어사전]({S}/glossary/)", "",
         "## 지역별 분양정보", ""]
    for nm, sl in G.SIDO:
        n = sum(1 for h in all_h if h["sido"] == nm)
        if n: L.append(f"- [{nm} 분양정보]({S}/bunyang/{sl}/): {n}개 단지")
    if KW_INDEX:
        L += ["", "## 키워드별 분양정보", "", f"- [분양·청약 키워드 모음]({S}/keywords/)"]
        for g0 in ("월별", "유형", "브랜드"):
            L += [f"- [{kw} 분양정보]({S}{u}): {n}개 단지" for g, kw, u, n in KW_INDEX if g == g0]
    L += ["", "## 청약·분양 가이드", ""]
    for f in sorted(glob.glob(os.path.join(G.ROOT, "guide", "*", "index.html"))):
        slug = os.path.basename(os.path.dirname(f))
        m = _meta(f)
        if m and "이동" not in m[0]: L.append(f"- [{m[0]}]({S}/guide/{slug}/): {m[1]}")
    if reps:
        L += ["", "## 최근 주간 리포트", ""] + [f"- [{r['title']}]({S}/news/weekly/{r['id']}/)" for r in reps[:4] if isinstance(r, dict) and r.get("id")]
    L += ["", "## 지금 청약 중·예정 단지 (상위 40)", ""]
    for h in live[:40]:
        st = G.status(h)[1]; pr = G.price_range(h)
        L.append(f"- [{h['name']}]({S}/danji/{h['id']}/): {G.short_addr(h['addr'])} · {G.cat_label(h)} {h['units']:,}세대 · {st}" + (f" · 접수 {h['sp_b'] or h['r_b']}" if (h['sp_b'] or h['r_b']) else "") + (f" · 분양가 {pr}" if pr else ""))
    L += ["", f"전체 진행 단지의 핵심 정보는 [{S}/llms-full.txt]({S}/llms-full.txt)에 있습니다.", "",
          "## 제휴 현장 (광고)", "", f"- [청량리 시그니처]({S}/cheongnyangni/): 서울 동대문구 전농동 지역주택조합 조합원 모집. VISIT ONE 제휴 현장(광고)입니다.", f"- [화서역 호수공원 아너스빌]({S}/hwaseo-honorsville/): 경기 수원시 권선구 서둔동 476세대 민간분양 잔여세대. VISIT ONE 제휴 현장(광고)입니다.", f"- [쌍용 더 플래티넘 한강]({S}/lp/009-yangpyeong-ssangyong-platinum-hangang): 경기 양평군 양서면 용담리 지하 2층~지상 최고 19층 6개 동 333세대 아파트(경의중앙선 양수역). VISIT ONE 제휴 현장(광고)입니다.", f"- [산곡역 자이 힐스테이트 & 하늘채]({S}/lp/008-sangok-xi-hillstate-haneulchae): 인천 부평구 산곡동 지하 3층~지상 33층 20개 동 2,706세대 아파트(7호선 산곡역). VISIT ONE 제휴 현장(광고)입니다.", f"- [제일풍경채 광주 포에듀]({S}/lp/007-gwangju-jeil-foredu): 경기 광주시 탄벌동 지하 2층~지상 29층 6개 동 572세대 아파트. VISIT ONE 제휴 현장(광고)입니다.", f"- [힐스테이트 송파 더 그리드]({S}/lp/006-songpa-hillstate-the-grid): 서울 송파구 장지동 지하 4층~지상 16층 10개 동 오피스텔 1,393실. VISIT ONE 제휴 현장(광고)입니다.", f"- [천안아산역 그랑시티 필하우스]({S}/lp/005-cheonanasan-grandcity-feelhaus): 충남 아산시 배방읍 지하 2층~지상 28층 14개 동 1,534세대 아파트. VISIT ONE 제휴 현장(광고)입니다.", f"- [화성 향남 롯데캐슬 시그니처]({S}/lp/004-hyangnam-lottecastle-signature): 경기 화성시 향남읍 상신리 지하 3층~지상 29층 17개 동 1,542세대 아파트. VISIT ONE 제휴 현장(광고)입니다.", f"- [창원자이 더 스카이]({S}/lp/003-changwon-xi-the-sky): 경남 창원시 성산구 중앙동 지하 5층~지상 49층 519세대 주상복합. VISIT ONE 제휴 현장(광고)입니다.", "",
          "## 이용 안내", "", "- 청약 자격·일정은 반드시 청약홈 입주자모집공고 원문을 확인하세요.", "- 인용 시 출처를 'VISIT ONE 비지트원(visitone.co.kr), 청약홈 공공데이터 기반'으로 표기해 주세요."]
    open(os.path.join(G.ROOT, "llms.txt"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    F = [f"# VISIT ONE 비지트원 · 진행 중 분양 단지 전체 ({updated} 기준)", "", "> 각 단지의 핵심 사실입니다. 출처: 한국부동산원 청약홈 공공데이터. 상세 페이지 링크를 함께 표기합니다.", ""]
    for h in live:
        F += [f"## {h['name']}", f"URL: {S}/danji/{h['id']}/"] + [f"- {x}" for x in G.facts(h)] + [""]
    open(os.path.join(G.ROOT, "llms-full.txt"), "w", encoding="utf-8").write("\n".join(F))

PRESS_DB = {"news": {}, "blog": {}}
NEWS_LIST = []

def before_pages(all_h, geo, today):
    """단지 페이지 만들기 전에 실행: 실거래 비교, 분양권, 뉴스·블로그 수집"""
    global PRESS_DB, NEWS_LIST
    for fn, args in ((market_compare, (all_h, geo, today)), (presale, (all_h, geo, today))):
        try: fn(*args)
        except Exception as e: print(fn.__name__, "error", e)
    try:
        PRESS_DB = fetch_press(all_h)
        NEWS_LIST = sorted(PRESS_DB.get("news", {}).values(), key=lambda x: x["date"], reverse=True)
        for x in NEWS_LIST: x["rel"] = [h["id"] for h in press_rel(all_h, x["title"] + " " + x["desc"])]
    except Exception as e: print("press fetch error", e)

def danji_extra(h):
    return pre_box(h) + danji_press(h, PRESS_DB, NEWS_LIST)

# ═════════════════════════ 5) LIVE 표시 ═════════════════════════
def now_kst():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))

def live_badge(extra=""):
    n = now_kst()
    return (f'<span class="live" data-ts="{n.isoformat()}"><i></i>LIVE</span> '
            f'<span class="live-t">{n.month}.{n.day} {n:%H:%M} 업데이트</span>{(" · " + extra) if extra else ""}')

LIVE_JS = ("<script>(function(){document.querySelectorAll('.live[data-ts]').forEach(function(e){var t=new Date(e.dataset.ts),m=Math.round((Date.now()-t)/60000),s;"
           "if(isNaN(m))return;s=m<1?'방금':m<60?m+'분 전':m<1440?Math.floor(m/60)+'시간 전':Math.floor(m/1440)+'일 전';var n=e.nextElementSibling;if(n)n.textContent=s+' 업데이트';});})();</script>")

# ═════════════════════════ 6) 분양권 프리미엄 ═════════════════════════
SILV = "https://apis.data.go.kr/1613000/RTMSDataSvcSilvTrade/getRTMSDataSvcSilvTrade"

def fetch_silv(lawd, ym, cache, today):
    k = f"S:{lawd}:{ym}"
    final = ym < (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y%m")
    if final and k in cache and (not cache[k] or len(cache[k][0]) >= 6): return cache[k]   # 이름·지번 없는 옛 형식이면 다시 받기
    key = os.environ.get("APPLYHOME_KEY")
    if not key: return cache.get(k, [])
    out, page = [], 1
    while True:
        t = _get(SILV + "?" + urllib.parse.urlencode({"serviceKey": key, "LAWD_CD": lawd, "DEAL_YMD": ym, "numOfRows": 1000, "pageNo": page}))
        try: root = ET.fromstring(t)
        except Exception: break
        items = root.findall(".//item")
        for it in items:
            g = lambda n: (it.findtext(n) or "").strip()
            if g("cdealType") in ("O", "Y"): continue
            try:
                out.append([g("aptNm"), round(float(g("excluUseAr") or 0), 1), int(g("dealAmount").replace(",", "") or 0),
                            f'{g("dealYear")}-{int(g("dealMonth") or 0):02d}-{int(g("dealDay") or 0):02d}'])
            except Exception: pass
        total = int(root.findtext(".//totalCount") or 0)
        if page * 1000 >= total or not items: break
        page += 1
    cache[k] = out
    time.sleep(0.05)
    return out

def _nm(s):
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s or "")
    return re.sub(r"[\s·\-_.,]|아파트|단지$", "", s)

def presale(all_h, geo, today):
    """분양 단지 이름과 같은 분양권 전매 거래를 찾아 h['pre'] = [{label, excl, price, avg, n, last, lo, hi}]"""
    targets = [h for h in all_h if h["cat"] in ("A", "R", "T") and h["types"] and G.d(h["c_b"]) and G.d(h["c_b"]) <= today]
    if not targets: return
    reg = region_codes(targets, geo)
    cache = _load("silv.json", {})
    months = [(today.replace(day=1) - dt.timedelta(days=31 * i)).strftime("%Y%m") for i in range(6)]
    by = {}
    for h in targets:
        r = reg.get(h["id"])
        if r: by.setdefault(r[0], []).append(h)
    for lawd, hs in by.items():
        tr = []
        for ym in months: tr += fetch_silv(lawd, ym, cache, today)
        if not tr: continue
        for h in hs:
            hn = _nm(h["name"])
            if len(hn) < 3: continue
            mine = [x for x in tr if x[0] and (_nm(x[0]) in hn or hn in _nm(x[0]))]
            if not mine: continue
            rows = {}
            for t in h["types"]:
                if not t["excl"] or not t["price"]: continue
                same = [x for x in mine if abs(x[1] - t["excl"]) <= 1]
                if not same: continue
                k = int(t["excl"])
                ps = sorted(x[2] for x in same)
                cand = dict(label=t["label"], excl=t["excl"], price=t["price"], avg=int(sum(ps) / len(ps)), n=len(ps), lo=ps[0], hi=ps[-1],
                            last=max(x[3] for x in same))
                if k not in rows or t["price"] > rows[k]["price"]: rows[k] = cand
            if rows: h["pre"] = sorted(rows.values(), key=lambda x: x["excl"])
    keep = set(months)
    cache = {k: v for k, v in cache.items() if k.split(":")[2] in keep}
    _save("silv.json", cache)

def pre_box(h):
    rows = h.get("pre") or []
    if not rows: return ""
    won = G.won
    trs = ""
    for r in rows:
        prem = r["avg"] - r["price"]
        tag = (f'<span class="mk-hi">웃돈 약 {won(prem)}</span>' if prem > 300 else
               f'<span class="mk-lo">분양가보다 약 {won(-prem)} 낮게 거래</span>' if prem < -300 else '<span class="mk-eq">분양가 수준</span>')
        trs += (f'<tr><td><b>{esc(r["label"])}</b><small>{r["excl"]:.0f}㎡</small></td><td>{won(r["price"])}</td>'
                f'<td class="pr">{won(r["avg"])}<small>{r["n"]}건 · {won(r["lo"])}~{won(r["hi"])} · 최근 {r["last"]}</small></td><td>{tag}</td></tr>')
    return (f'<h2>분양권 실거래가 · 프리미엄</h2><p class="muted">최근 6개월 국토교통부 분양권 전매 실거래 신고 중 이 단지·같은 면적(전용 ±1㎡) 거래입니다.</p>'
            f'<div class="tw"><table class="tbl dt mk"><thead><tr><th>타입</th><th>최고 분양가</th><th>분양권 평균 거래가</th><th>프리미엄(추정)</th></tr></thead><tbody>{trs}</tbody></table></div>'
            f'<p class="muted">※ 프리미엄은 평균 거래가에서 타입별 최고 분양가를 뺀 단순 추정치이며, 층·옵션·발코니 확장 비용에 따라 실제와 다릅니다. 출처: 국토교통부 실거래가 공개시스템</p>')

# ═════════════════════════ 7) 분양 뉴스 (NAVER API HUB) ═════════════════════════
NAVER = "https://naverapihub.apigw.ntruss.com/search/v1/"
STOCK_RE = re.compile(r"IPO|공모주|공모가|상장|수요예측|코스닥|코스피|증권신고|유상증자|새내기주|청약증거금")
HOUSE_RE = re.compile(r"아파트|주택|가구|세대|분양|단지|오피스텔|임대|재건축|재개발|입주|부동산")
def is_housing(x):
    t = (x.get("title") or "") + " " + (x.get("desc") or "")
    return not STOCK_RE.search(t) or bool(HOUSE_RE.search(x.get("title") or ""))

PRESS_Q = ["아파트 분양", "청약 일정", "무순위 청약", "분양가", "견본주택 개관", "민간임대 아파트", "분양권 전매"]
OUTLET = {"chosun": "조선일보", "joongang": "중앙일보", "donga": "동아일보", "hani": "한겨레", "khan": "경향신문", "mk.co.kr": "매일경제",
          "hankyung": "한국경제", "sedaily": "서울경제", "mt.co.kr": "머니투데이", "edaily": "이데일리", "fnnews": "파이낸셜뉴스", "asiae": "아시아경제",
          "heraldcorp": "헤럴드경제", "news1": "뉴스1", "newsis": "뉴시스", "yna.co.kr": "연합뉴스", "yonhapnews": "연합뉴스", "kbs": "KBS", "mbc": "MBC",
          "sbs": "SBS", "ytn": "YTN", "jtbc": "JTBC", "nocutnews": "노컷뉴스", "inews24": "아이뉴스24", "etoday": "이투데이", "ajunews": "아주경제",
          "newspim": "뉴스핌", "dailian": "데일리안", "kukinews": "쿠키뉴스", "metroseoul": "메트로신문", "seoul.co.kr": "서울신문", "segye": "세계일보",
          "kmib": "국민일보", "munhwa": "문화일보", "hankookilbo": "한국일보", "bizwatch": "비즈워치", "businesspost": "비즈니스포스트",
          "dnews": "대한경제", "housingherald": "하우징헤럴드", "rcast": "알캐스트", "ddaily": "디지털데일리", "biz.chosun": "조선비즈", "mbn": "MBN"}

def naver(path, params):
    cid, sec = os.environ.get("NAVER_CLIENT_ID"), os.environ.get("NAVER_CLIENT_SECRET")
    if not (cid and sec): return []
    t = _get(NAVER + path + "?" + urllib.parse.urlencode(params), {"X-NCP-APIGW-API-KEY-ID": cid, "X-NCP-APIGW-API-KEY": sec})
    try: return json.loads(t).get("items") or []
    except Exception: return []

def outlet(url):
    host = urllib.parse.urlparse(url or "").netloc.lower()
    for k, v in OUTLET.items():
        if k in host: return v
    return re.sub(r"^(www|m|news|biz)\.", "", host).split(":")[0]

def strip_tags(s): return _html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()

def pubdate(s):
    try: return dt.datetime.strptime(s, "%a, %d %b %Y %H:%M:%S %z").astimezone(dt.timezone(dt.timedelta(hours=9)))
    except Exception: return None

def fetch_press(all_h):
    db = _load("press.json", {"news": {}, "blog": {}})
    if os.environ.get("NAVER_CLIENT_ID"):
        for q in PRESS_Q:
            for it in naver("news", {"query": q, "display": 40, "sort": "date"}):
                url = it.get("originallink") or it.get("link")
                if not url or url in db["news"]: continue
                p = pubdate(it.get("pubDate", ""))
                db["news"][url] = dict(url=url, nlink=it.get("link"), title=strip_tags(it.get("title")), desc=strip_tags(it.get("description")),
                                       src=outlet(url), date=p.strftime("%Y-%m-%d %H:%M") if p else "", q=q)
            time.sleep(0.15)
        # 진행 단지별 블로그 후기 (3일마다 갱신)
        today = G.TODAY.isoformat()
        for h in all_h:
            if G.status(h)[0] == "마감": continue
            b = db["blog"].get(h["id"])
            if b and b.get("at") and (G.TODAY - G.d(b["at"])).days < 3: continue
            items = naver("blog", {"query": re.sub(r"\(.*?\)", "", h["name"]).strip() + " 분양", "display": 5, "sort": "sim"})
            db["blog"][h["id"]] = dict(at=today, items=[dict(title=strip_tags(x.get("title")), url=x.get("link"), name=strip_tags(x.get("bloggername")),
                                                             date=x.get("postdate", "")) for x in items])
            time.sleep(0.1)
        news = sorted([x for x in db["news"].values() if is_housing(x)], key=lambda x: x["date"], reverse=True)[:400]
        db["news"] = {x["url"]: x for x in news}
        _save("press.json", db)
    return db

def press_rel(all_h, text):
    hits = []
    for h in all_h:
        n = re.sub(r"\(.*?\)", "", h["name"]).strip()
        if len(n) >= 5 and n in text: hits.append(h)
    return hits[:3]

def press_page(db, all_h, updated):
    news = sorted(db.get("news", {}).values(), key=lambda x: x["date"], reverse=True)
    for x in news: x["rel"] = [h["id"] for h in press_rel(all_h, x["title"] + " " + x["desc"])]
    byid = {h["id"]: h for h in all_h}
    lis = ""
    for x in news[:150]:
        rel = "".join(f'<a class="prel" href="/danji/{i}/">{esc(byid[i]["name"])} · {G.status(byid[i])[1]}</a>' for i in x["rel"] if i in byid)
        lis += (f'<li class="pr-item"><small class="nd">{esc(x["src"])} · {esc(x["date"])}</small><a class="pr-t" href="{esc(x["url"])}" target="_blank" rel="noopener nofollow">{esc(x["title"])}</a>'
                f'<p>{esc(x["desc"][:140])}</p><div class="pr-f">{rel}<a class="pr-more" href="{esc(x["url"])}" target="_blank" rel="noopener nofollow">원문 보기 →</a></div></li>')
    body = (f'<header class="ph"><p class="cat">PRESS</p><h1>분양 뉴스</h1><p class="lead">분양·청약 관련 언론 보도를 매일 모았습니다. 기사에 나온 단지가 VISIT ONE 분양정보에 있으면 청약 일정과 함께 바로 연결해 드립니다.</p>'
            f'<p class="liveline">{live_badge("네이버 뉴스 검색")}</p></header>'
            f'<ul class="press">{lis or "<li class=none>뉴스를 모으는 중입니다.</li>"}</ul>'
            f'<p class="muted src">기사의 저작권은 각 언론사에 있습니다. 제목과 요약은 네이버 검색 결과를 인용했으며, 전체 내용은 원문에서 확인하세요.</p>{LIVE_JS}')
    G.page(G.ROOT, "/news/press/", "분양 뉴스 · 오늘의 분양·청약 보도", "아파트 분양, 청약, 무순위, 분양가 관련 언론 보도를 매일 모아 관련 단지 청약 정보와 함께 보여드립니다.",
           body, [("분양 소식", "/news/"), ("분양 뉴스", "/news/press/")], [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "분양 뉴스", "url": G.SITE + "/news/press/"}],
           og_type="website", updated=updated, robots="index,follow")
    return [("/news/press/", "0.7", "daily")], news

def danji_press(h, db, news):
    """단지 상세용: 관련 뉴스 + 블로그"""
    n = [x for x in news if h["id"] in (x.get("rel") or [])][:5]
    b = (db.get("blog", {}).get(h["id"]) or {}).get("items") or []
    if not n and not b: return ""
    out = ""
    if n:
        out += '<h2>관련 뉴스</h2><ul class="press sm">' + "".join(
            f'<li class="pr-item"><small class="nd">{esc(x["src"])} · {esc(x["date"][:10])}</small><a class="pr-t" href="{esc(x["url"])}" target="_blank" rel="noopener nofollow">{esc(x["title"])}</a></li>' for x in n) + "</ul>"
    if b:
        out += '<h2>블로그 후기·분석</h2><ul class="press sm">' + "".join(
            f'<li class="pr-item"><small class="nd">{esc(x["name"])} · {esc(x["date"][:4])}.{esc(x["date"][4:6])}.{esc(x["date"][6:8])}</small><a class="pr-t" href="{esc(x["url"])}" target="_blank" rel="noopener nofollow">{esc(x["title"])}</a></li>' for x in b) + "</ul>"
    return out + '<p class="muted">외부 글은 작성자 의견이며 VISIT ONE의 입장과 다를 수 있습니다.</p>'


# ───────────────────── 키워드 랜딩 페이지 (SEO·GEO) ─────────────────────
BRANDS = [("자이", ["자이"], "GS건설"), ("힐스테이트", ["힐스테이트"], "현대건설·현대엔지니어링"), ("래미안", ["래미안"], "삼성물산"),
          ("푸르지오", ["푸르지오"], "대우건설"), ("더샵", ["더샵"], "포스코이앤씨"), ("아이파크", ["아이파크"], "HDC현대산업개발"),
          ("롯데캐슬", ["롯데캐슬"], "롯데건설"), ("e편한세상", ["e편한세상", "이편한세상"], "DL이앤씨"), ("디에트르", ["디에트르"], "대방건설"),
          ("수자인", ["수자인"], "한양"), ("에피트", ["에피트"], "HL디앤아이한라"), ("호반써밋", ["호반써밋"], "호반건설"),
          ("두산위브", ["두산위브", "위브"], "두산건설"), ("서희스타힐스", ["서희스타힐스"], "서희건설"), ("중흥S-클래스", ["중흥", "S-클래스"], "중흥건설"),
          ("한화포레나", ["포레나"], "한화 건설부문"), ("SK뷰", ["SK뷰", "sk뷰"], "SK에코플랜트"), ("더휴", ["더휴"], "한신공영"),
          ("엘리프", ["엘리프"], "계룡건설"), ("해링턴", ["해링턴"], "효성중공업"), ("제일풍경채", ["풍경채"], "제일건설"),
          ("어울림", ["어울림"], "금호건설"), ("센트레빌", ["센트레빌"], "동부건설"), ("하늘채", ["하늘채"], "코오롱글로벌"),
          ("데시앙", ["데시앙"], "태영건설"), ("예미지", ["예미지"], "금성백조"), ("우미린", ["우미린"], "우미건설"),
          ("디에이치", ["디에이치"], "현대건설"), ("아크로", ["아크로"], "DL이앤씨"), ("르엘", ["르엘"], "롯데건설"), ("스위첸", ["스위첸"], "KCC건설")]
TYPE_KW = [("아파트", "A", "아파트", "민영·공공 아파트 일반분양"), ("오피스텔", "O", "오피스텔·도시형생활주택", "오피스텔과 도시형생활주택"),
           ("민간임대", "P", "민간임대 아파트", "공공지원·장기일반 민간임대 아파트"), ("무순위-줍줍", "R", "무순위 청약(줍줍)", "무순위·잔여세대·계약취소주택 재공급"),
           ("임의공급", "T", "임의공급 아파트", "청약 미달 후 사업주체가 선착순 등으로 공급하는 임의공급")]

def _q(p): return urllib.parse.quote(p)

_KO_PREFIX = {"/분양/": _q("/분양/"), "/브랜드/": _q("/브랜드/"), "/청약일정/": _q("/청약일정/"), "/건설사/": _q("/건설사/")}
def fixhref(t):
    for a, b in _KO_PREFIX.items(): t = t.replace('href="' + a, 'href="' + b)
    return t

def _month_ok(ym):
    t = G.TODAY
    lo = (t.year, t.month - 2) if t.month > 2 else (t.year - 1, t.month + 10)
    return ym >= lo

def kpage(path, title, desc, body, crumbs, ld, updated):
    """한글 경로 페이지 생성 후 canonical·og:url·breadcrumb URL을 퍼센트 인코딩으로 정리"""
    G.page(G.ROOT, path, title, desc, body, crumbs, ld, og_type="website", updated=updated)
    f = os.path.join(G.ROOT, path.strip("/"), "index.html")
    t = fixhref(open(f, encoding="utf-8").read())
    for _, h in crumbs + [("", path)]:
        if any(ord(c) > 127 for c in h): t = t.replace(G.SITE + h + '"', G.SITE + _q(h) + '"')
    open(f, "w", encoding="utf-8").write(t)
    return _q(path)

def sgg_of(h):
    p = (h["addr"] or "").split()
    return p[1] if len(p) > 1 else ""

def _stats(items):
    live = [h for h in items if G.status(h)[0] != "마감"]
    done = [h for h in items if G.status(h)[0] == "마감" and h.get("rate_all") and h["cat"] != "R"] or [h for h in items if G.status(h)[0] == "마감" and h.get("rate_all")]
    nxt = sorted([h for h in live if G.d(h["sp_b"] or h["r_b"]) and G.d(h["sp_b"] or h["r_b"]) >= G.TODAY], key=lambda h: h["sp_b"] or h["r_b"])
    top = max(done, key=lambda h: h["rate_all"]) if done else None
    rs = sorted(h["rate_all"] for h in done)
    avg = (round(rs[len(rs) // 2], 1) if len(rs) % 2 else round((rs[len(rs) // 2 - 1] + rs[len(rs) // 2]) / 2, 1)) if rs else None
    units = sum(h["units"] for h in items)
    return live, done, nxt, top, avg, units

def kw_body(kw, intro, items, related, updated, faq_extra=None):
    live, done, nxt, top, avg, units = _stats(items)
    sm = [f"{kw} 관련 분양 단지는 최근 기준 {len(items)}곳, 총 {units:,}세대이며 이 중 {len(live)}곳이 청약 예정·진행 중입니다."]
    if nxt: sm.append(f"다음 청약은 {nxt[0]['name']}({G.kdate(nxt[0]['sp_b'] or nxt[0]['r_b'])} 접수)입니다.")
    if top: sm.append(f"최근 마감 단지 경쟁률 중간값은 {avg}:1이고, 가장 높았던 곳은 {top['name']}({G.cr_txt(top['rate_all'])})입니다.")
    faq = [(f"{kw} 앞으로 청약할 수 있는 곳은?", (", ".join(f"{h['name']}({G.kdate(h['sp_b'] or h['r_b'])})" for h in nxt[:5]) + " 등이 접수 예정·진행 중입니다.") if nxt else "현재 접수 예정인 단지가 없습니다. 새 공고가 나오면 매일 자동으로 이 페이지에 추가됩니다."),
           (f"{kw} 경쟁률은 어느 정도인가요?", f"최근 마감된 {len(done)}개 단지의 경쟁률 중간값은 {avg}:1입니다. 최고는 {top['name']}({G.cr_txt(top['rate_all'])})였습니다." if top else "아직 경쟁률이 집계된 마감 단지가 없습니다.")] + (faq_extra or [])
    rows_live = "".join(G.row(h) for h in sorted(live, key=lambda h: h["sp_b"] or h["r_b"] or "9"))
    rows_done = "".join(G.row(h) for h in sorted([h for h in items if G.status(h)[0] == "마감"], key=lambda h: h["sp_b"] or h["r_b"] or "", reverse=True)[:30])
    rel = ('<h2>함께 찾는 키워드</h2><div class="kwl">' + "".join(f'<a href="{u}">{esc(n)}</a>' for n, u in related) + "</div>") if related else ""
    body = (f'<header class="ph"><p class="cat">KEYWORD</p><h1>{esc(kw)} 분양정보 · 청약일정</h1><p class="lead">{intro}</p></header>'
            '<section class="sum" aria-label="한눈에 보기"><h2>한눈에 보기</h2><ul>' + "".join(f"<li>{esc(x)}</li>" for x in sm) + f'</ul><p class="muted">출처: 한국부동산원 청약홈 공공데이터 · 기준일 {updated} · 매일 자동 업데이트</p></section>'
            + (f'<h2>청약 예정·진행 중 <small>{len(live)}곳</small></h2><ul class="drs">{rows_live}</ul>' if live else '<p class="none">지금은 청약 예정·진행 중인 단지가 없습니다.</p>')
            + (f'<h2>최근 마감 단지</h2><ul class="drs">{rows_done}</ul>' if rows_done else "")
            + '<section class="faq"><h2>자주 묻는 질문</h2>' + "".join(f"<details><summary>{esc(a)}</summary><p>{esc(b)}</p></details>" for a, b in faq) + "</section>" + rel)
    ld = [{"@context": "https://schema.org", "@type": "CollectionPage", "name": f"{kw} 분양정보 · 청약일정", "dateModified": updated, "inLanguage": "ko-KR", "abstract": " ".join(sm),
           "isPartOf": {"@type": "WebSite", "name": "VISIT ONE 비지트원", "url": G.SITE + "/"}},
          {"@context": "https://schema.org", "@type": "ItemList", "name": f"{kw} 분양 단지", "numberOfItems": len(items),
           "itemListElement": [{"@type": "ListItem", "position": i + 1, "url": f"{G.SITE}/danji/{h['id']}/", "name": h["name"]} for i, h in enumerate((live + [x for x in items if x not in live])[:50])]},
          {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": a, "acceptedAnswer": {"@type": "Answer", "text": b}} for a, b in faq]}]
    return body, ld, sm


# ── 확장 키워드 (2026-11-09): 건설사 자동 인식 · 평형 · 가격대 · 시군구×월
CNST_ALIAS = {"지에스건설": "GS건설", "아이파크현대산업개발": "HDC현대산업개발", "에이치디씨현대산업개발": "HDC현대산업개발", "에스케이에코플랜트": "SK에코플랜트",
              "에이치엘디앤아이한라": "HL디앤아이한라", "디엘이앤씨": "DL이앤씨", "디엘건설": "DL건설", "케이씨씨건설": "KCC건설", "비에스한양": "BS한양",
              "에이치제이중공업": "HJ중공업", "케이씨건설": "KC건설", "지에스이앤알": "GS E&R"}
def cnst_names(h):
    out = []
    for part in re.split(r"[,/·]", h.get("cnst") or ""):
        n = re.sub(r"\(주\)|㈜|주식회사|\s", "", part).strip()
        if len(n) < 2: continue
        n = CNST_ALIAS.get(n, n)
        if n not in out: out.append(n)
    return out

SIZE_KW = [("59", "59㎡(24평형)", 0, 61), ("74", "74㎡(29평형)", 61, 80), ("84", "84㎡(34평형)", 80, 86), ("중대형", "중대형(85㎡ 초과)", 86, 999)]
def size_keys(h):
    ks = set()
    for t in h.get("types") or []:
        e = t.get("excl") or 0
        for k, _, lo, hi in SIZE_KW:
            if e and lo <= e < hi: ks.add(k)
    return ks

PRICE_KW = [("3억-이하", "3억 이하", 0, 30000), ("3억대", "3억대", 30000, 40000), ("4억대", "4억대", 40000, 50000), ("5억대", "5억대", 50000, 60000),
            ("6억대", "6억대", 60000, 70000), ("7억대", "7억대", 70000, 80000), ("8-9억대", "8~9억대", 80000, 100000), ("10억-이상", "10억 이상", 100000, 10 ** 9)]
def entry_price(h):
    ps = [t.get("price") for t in (h.get("types") or []) if t.get("price")]
    return min(ps) if ps else 0

KW_INDEX = []   # (분류, 이름, url, 단지수)
ARCHIVE = []    # generate.py가 채움: 수집 기간이 지난 단지(마감)

def keyword_pages(all_h, updated):
    out = []; KW_INDEX.clear()
    import shutil
    # 키워드 페이지 폴더는 지우지 않음(한 번 만든 주소 유지). 지난 단지(ARCHIVE)까지 포함해서 집계
    all_h = list(all_h) + [h for h in ARCHIVE if h["id"] not in {x["id"] for x in all_h}]
    yr = G.TODAY.year
    def mk(group, kw, path, intro, items, crumbs, related, title=None, desc=None, faq_extra=None, prio="0.7"):
        if len(items) < 2: return
        body, ld, sm = kw_body(kw, intro, items, related, updated, faq_extra)
        url = kpage(path, title or f"{kw} 분양정보·청약일정 {yr}", desc or (" ".join(sm))[:155], body, crumbs, ld, updated)
        KW_INDEX.append((group, kw, url, len(items))); out.append((url, prio, "daily"))
    # 1) 시·군·구
    by = {}
    for h in all_h:
        if sgg_of(h): by.setdefault((h["sido"], sgg_of(h)), []).append(h)
    sgg_list = sorted(by.items(), key=lambda kv: -len(kv[1]))
    for (sd, sg), items in sgg_list:
        sib = [(f"{sd} {s2} 분양", f"/분양/{_q(sd + '-' + s2)}/") for (d2, s2), v in sgg_list if d2 == sd and s2 != sg and len(v) >= 2][:10]
        sib = [(f"{sd} 분양정보", f"/bunyang/{G.SIDO_SLUG.get(sd, '')}/")] + sib
        mk("지역", f"{sd} {sg}", f"/분양/{sd}-{sg}/", f"{sd} {sg}에서 공급되는 아파트·오피스텔·무순위·민간임대 분양 단지의 청약 일정, 분양가, 경쟁률을 모았습니다.",
           items, [("분양정보", "/bunyang/"), (sd, f"/bunyang/{G.SIDO_SLUG.get(sd, '')}/"), (sg, f"/분양/{sd}-{sg}/")], sib,
           title=f"{sd} {sg} 분양정보·청약일정 {yr} | {sg} 아파트 분양")
    # 2) 유형 + 시도×유형
    for slug, cat, kw, what in TYPE_KW:
        items = [h for h in all_h if h["cat"] == cat]
        rel = [(f"{sd} {kw}", f"/분양/{_q(sd + '-' + slug)}/") for sd, _ in G.SIDO if sum(1 for h in items if h["sido"] == sd) >= 2]
        mk("유형", kw, f"/분양/{slug}/", f"전국 {what} 단지의 청약 일정, 분양가, 경쟁률을 지역별로 정리했습니다.", items,
           [("분양정보", "/bunyang/"), (kw, f"/분양/{slug}/")], rel + [(k2, f"/분양/{_q(s2)}/") for s2, _, k2, _ in TYPE_KW if s2 != slug], prio="0.8")
        for sd, _ in G.SIDO:
            it2 = [h for h in items if h["sido"] == sd]
            mk("지역×유형", f"{sd} {kw}", f"/분양/{sd}-{slug}/", f"{sd} 지역 {what} 단지의 청약 일정, 분양가, 경쟁률입니다.", it2,
               [("분양정보", "/bunyang/"), (kw, f"/분양/{slug}/"), (sd, f"/분양/{sd}-{slug}/")], [(f"전국 {kw}", f"/분양/{_q(slug)}/"), (f"{sd} 분양정보", f"/bunyang/{G.SIDO_SLUG.get(sd, '')}/")] + [(x, u) for x, u in rel if not x.startswith(sd)][:8])
    # 3) 월별 청약 일정
    months = {}
    for h in all_h:
        x = G.d(h["sp_b"] or h["r_b"])
        if x: months.setdefault((x.year, x.month), []).append(h)
    mlist = sorted(months)
    for (y, m) in mlist:
        rel = [(f"{y2}년 {m2}월 청약 일정", f"/청약일정/{_q(f'{y2}년-{m2}월')}/") for (y2, m2) in mlist if (y2, m2) != (y, m) and _month_ok((y2, m2)) and len(months[(y2, m2)]) >= 2][-5:]
        mk("월별", f"{y}년 {m}월 청약", f"/청약일정/{y}년-{m}월/", f"{y}년 {m}월에 청약 접수하는 전국 아파트·오피스텔·무순위·민간임대 단지를 접수일 순으로 정리했습니다.",
           months[(y, m)], [("청약캘린더", "/calendar/"), (f"{y}년 {m}월", f"/청약일정/{y}년-{m}월/")], [("청약캘린더", "/calendar/"), ("주간 청약 리포트", "/news/weekly/")] + rel,
           title=f"{y}년 {m}월 청약 일정 | 이번 달 아파트 청약·분양 일정", prio="0.8")
    # 4) 브랜드
    for name, keys, comp in BRANDS:
        items = [h for h in all_h if any(k.lower() in h["name"].lower() for k in keys)]
        mk("브랜드", name, f"/브랜드/{name}/", f"{name}({comp}) 아파트의 분양 일정, 청약 경쟁률, 분양가를 모았습니다.", items,
           [("분양정보", "/bunyang/"), (name, f"/브랜드/{name}/")], [(f"{n2} 분양", f"/브랜드/{_q(n2)}/") for n2, k2, _ in BRANDS if n2 != name and sum(1 for x in all_h if any(k.lower() in x["name"].lower() for k in k2)) >= 2][:12],
           title=f"{name} 분양 일정·청약 경쟁률 {yr} | {comp}",
           faq_extra=[(f"{name}는 어느 건설사 브랜드인가요?", f"{name}는 {comp}의 아파트 브랜드입니다. 같은 브랜드라도 단지마다 시행사·시공 참여사가 다를 수 있으니 공고문을 확인하세요.")])
    # 5) 주제
    mk("주제", "분양가상한제 아파트", "/분양/분양가상한제/", "분양가상한제가 적용된 단지는 주변 시세보다 분양가가 낮게 책정되는 대신 전매제한·실거주 의무가 붙을 수 있습니다.",
       [h for h in all_h if h.get("cap")], [("분양정보", "/bunyang/"), ("분양가상한제", "/분양/분양가상한제/")], [("전매제한 용어", "/glossary/jeonmae-jehan/"), ("분양가상한제 용어", "/glossary/bunyangga-sanghanje/")])
    mk("주제", "1000세대 이상 대단지", "/분양/대단지/", "1,000세대 이상 대단지 분양 단지입니다. 대단지는 커뮤니티 시설과 관리비 면에서 유리한 경우가 많습니다.",
       [h for h in all_h if h["units"] >= 1000], [("분양정보", "/bunyang/"), ("대단지", "/분양/대단지/")], [])
    # 6) 건설사 자동 인식 (3곳 이상)
    byc = {}
    for h in all_h:
        for c in cnst_names(h): byc.setdefault(c, []).append(h)
    clist = sorted([(c, v) for c, v in byc.items() if len(v) >= 3], key=lambda kv: -len(kv[1]))
    for c, items in clist:
        mk("건설사", f"{c}", f"/건설사/{c}/", f"{c} 시공 아파트·오피스텔 분양 단지의 청약 일정, 분양가, 경쟁률을 모았습니다. 공동 시공 단지도 포함합니다.", items,
           [("분양정보", "/bunyang/"), (c, f"/건설사/{c}/")], [(f"{c2} 분양", f"/건설사/{_q(c2)}/") for c2, _ in clist if c2 != c][:12],
           title=f"{c} 분양 단지·청약 일정 {yr}", prio="0.6")
    # 7) 평형별 (전국 + 시도, 3곳 이상)
    apt = [h for h in all_h if h["cat"] in ("A", "R", "T")]
    for k, lab, _, _ in SIZE_KW:
        items = [h for h in apt if k in size_keys(h)]
        rel = [(f"{sd} {lab} 분양", f"/분양/{_q(sd + '-' + k + '타입')}/") for sd, _ in G.SIDO if sum(1 for h in items if h["sido"] == sd) >= 3]
        if len(items) >= 3:
            mk("평형", f"{lab} 아파트", f"/분양/{k}타입/", f"전국에서 분양하는 전용 {lab} 아파트 단지의 청약 일정, 분양가, 경쟁률입니다.", items,
               [("분양정보", "/bunyang/"), (lab, f"/분양/{k}타입/")], rel + [(f"{l2} 아파트", f"/분양/{_q(k2 + '타입')}/") for k2, l2, _, _ in SIZE_KW if k2 != k], prio="0.7")
        for sd, _ in G.SIDO:
            it2 = [h for h in items if h["sido"] == sd]
            if len(it2) >= 3:
                mk("평형", f"{sd} {lab} 아파트", f"/분양/{sd}-{k}타입/", f"{sd} 지역 전용 {lab} 아파트 분양 단지의 청약 일정, 분양가, 경쟁률입니다.", it2,
                   [("분양정보", "/bunyang/"), (lab, f"/분양/{k}타입/"), (sd, f"/분양/{sd}-{k}타입/")], [(f"전국 {lab}", f"/분양/{_q(k + '타입')}/")] + [(x, u) for x, u in rel if not x.startswith(sd)][:8])
    # 8) 가격대별 (최저 분양가 기준, 3곳 이상)
    priced = [h for h in apt if entry_price(h)]
    for k, lab, lo, hi in PRICE_KW:
        items = [h for h in priced if lo <= entry_price(h) < hi]
        if len(items) < 3: continue
        mk("가격대", f"분양가 {lab} 아파트", f"/분양/{k}/", f"타입별 분양가 중 가장 낮은 금액이 {lab}인 아파트 분양 단지입니다. 실제 계약 금액은 층·옵션에 따라 달라집니다.", items,
           [("분양정보", "/bunyang/"), (lab, f"/분양/{k}/")], [(f"{l2} 분양", f"/분양/{_q(k2)}/") for k2, l2, lo2, hi2 in PRICE_KW if k2 != k and sum(1 for h in priced if lo2 <= entry_price(h) < hi2) >= 3],
           title=f"분양가 {lab} 아파트 분양 {yr} | 청약 일정·경쟁률", prio="0.7")
    # 9) 시군구 × 월 (3곳 이상)
    for (y, m) in mlist:
        for (sd, sg), items in sgg_list:
            it2 = [h for h in items if G.d(h["sp_b"] or h["r_b"]) and (G.d(h["sp_b"] or h["r_b"]).year, G.d(h["sp_b"] or h["r_b"]).month) == (y, m)]
            if len(it2) < 3: continue
            mk("지역×월", f"{sd} {sg} {y}년 {m}월 청약", f"/청약일정/{y}년-{m}월-{sd}-{sg}/", f"{sd} {sg}에서 {y}년 {m}월에 청약 접수하는 분양 단지를 접수일 순으로 정리했습니다.", it2,
               [("청약캘린더", "/calendar/"), (f"{y}년 {m}월", f"/청약일정/{y}년-{m}월/"), (sg, f"/청약일정/{y}년-{m}월-{sd}-{sg}/")],
               [(f"{y}년 {m}월 전국 청약 일정", f"/청약일정/{_q(f'{y}년-{m}월')}/"), (f"{sd} {sg} 분양", f"/분양/{_q(sd + '-' + sg)}/")],
               title=f"{sd} {sg} {y}년 {m}월 청약 일정 | {sg} 아파트 청약", prio="0.6")
    # 10) 키워드 허브
    groups = {}
    for g, kw, url, n in KW_INDEX: groups.setdefault(g, []).append((kw, url, n))
    hb = ['<header class="ph"><p class="cat">KEYWORDS</p><h1>분양·청약 키워드 모음</h1><p class="lead">지역, 유형, 월별 일정, 건설사 브랜드별로 분양·청약 정보를 모아 볼 수 있습니다. 매일 자동으로 업데이트됩니다.</p></header>']
    for g in ("월별", "지역×월", "유형", "평형", "가격대", "지역", "지역×유형", "브랜드", "건설사", "주제"):
        if g in groups: hb.append(f'<h2>{g}</h2><div class="kwl">' + "".join(f'<a href="{u}">{esc(k)} <i>{n}</i></a>' for k, u, n in groups[g]) + "</div>")
    G.page(G.ROOT, "/keywords/", "분양·청약 키워드 모음 | 지역·유형·월별·브랜드", "지역별, 유형별, 월별 청약 일정, 건설사 브랜드별 분양 정보를 키워드로 모아 봅니다.",
           "\n".join(hb), [("키워드", "/keywords/")], [{"@context": "https://schema.org", "@type": "CollectionPage", "name": "분양·청약 키워드 모음", "url": G.SITE + "/keywords/"}], og_type="website", updated=updated)
    out.append(("/keywords/", "0.8", "daily"))
    return out

def sgg_chips(sido, all_h):
    """시도 목록 페이지 상단에 붙일 시·군·구 키워드 링크"""
    c = {}
    for h in all_h:
        if h["sido"] == sido and sgg_of(h): c[sgg_of(h)] = c.get(sgg_of(h), 0) + 1
    xs = [(s, n) for s, n in sorted(c.items(), key=lambda kv: -kv[1]) if n >= 2]
    if not xs: return ""
    return fixhref('<span class="kwl kwl-in">' + "".join(f'<a href="/분양/{_q(sido + "-" + s)}/">{esc(s)} <i>{n}</i></a>' for s, n in xs) + "</span>")

_KWC = {}
def _kw_counts(all_h):
    if _KWC.get("n") == len(all_h): return _KWC
    c = {"n": len(all_h), "sgg": {}, "type": {}, "st": {}, "brand": {}, "month": {}}
    for h in all_h:
        if sgg_of(h): c["sgg"][(h["sido"], sgg_of(h))] = c["sgg"].get((h["sido"], sgg_of(h)), 0) + 1
        c["type"][h["cat"]] = c["type"].get(h["cat"], 0) + 1
        c["st"][(h["sido"], h["cat"])] = c["st"].get((h["sido"], h["cat"]), 0) + 1
        for name, keys, _ in BRANDS:
            if any(k.lower() in h["name"].lower() for k in keys): c["brand"][name] = c["brand"].get(name, 0) + 1
        x = G.d(h["sp_b"] or h["r_b"])
        if x: c["month"][(x.year, x.month)] = c["month"].get((x.year, x.month), 0) + 1
    _KWC.clear(); _KWC.update(c); return _KWC

def kw_links(h, all_h):
    """단지 페이지 → 해당 키워드 페이지 내부 링크"""
    c = _kw_counts(all_h); L = []
    sg = sgg_of(h)
    if sg and c["sgg"].get((h["sido"], sg), 0) >= 2: L.append((f"{h['sido']} {sg} 분양", f"/분양/{_q(h['sido'] + '-' + sg)}/"))
    for slug, cat, kw, _ in TYPE_KW:
        if cat == h["cat"]:
            if c["st"].get((h["sido"], cat), 0) >= 2: L.append((f"{h['sido']} {kw}", f"/분양/{_q(h['sido'] + '-' + slug)}/"))
            if c["type"].get(cat, 0) >= 2: L.append((f"전국 {kw}", f"/분양/{_q(slug)}/"))
    for name, keys, _ in BRANDS:
        if any(k.lower() in h["name"].lower() for k in keys) and c["brand"].get(name, 0) >= 2:
            L.append((f"{name} 분양", f"/브랜드/{_q(name)}/")); break
    x = G.d(h["sp_b"] or h["r_b"])
    if x and _month_ok((x.year, x.month)) and c["month"].get((x.year, x.month), 0) >= 2: L.append((f"{x.year}년 {x.month}월 청약 일정", f"/청약일정/{_q(f'{x.year}년-{x.month}월')}/"))
    if h.get("cap"): L.append(("분양가상한제 아파트", f"/분양/{_q('분양가상한제')}/"))
    if not L: return ""
    return fixhref('<h2>관련 키워드</h2><div class="kwl">' + "".join(f'<a href="{u}">{esc(n)}</a>' for n, u in L) + '<a href="/keywords/">키워드 전체 →</a></div>')

def month_links(all_h):
    c = _kw_counts(all_h)
    ms = sorted(k for k, v in c["month"].items() if v >= 2 and _month_ok(k))[-5:]
    if not ms: return ""
    return fixhref('<div class="kwl">' + "".join(f'<a href="/청약일정/{_q(f"{y}년-{m}월")}/">{y}년 {m}월 청약 일정</a>' for y, m in ms) + '<a href="/keywords/">분양 키워드 전체 →</a></div>')


# ═════════════════════════ 청약 가점 계산기 (2026-11-11) ═════════════════════════
def score_rows(hs):
    """단지별 타입 당첨가점(해당지역 우선) → data/scores.json"""
    out = []
    for h in hs:
        ts = []
        for c in h.get("cmp") or []:
            sc = (c.get("score") or {}).get("해당지역") or next(iter((c.get("score") or {}).values()), None)
            try:
                lo, av, tp = float(sc[0]), float(sc[1]), float(sc[2])
                if lo > 0: ts.append([c.get("label") or "", round(lo), round(av, 1), round(tp)])
            except Exception: pass
        if ts:
            out.append({"id": h["id"], "n": h["name"], "s": h["sido"], "a": G.short_addr(h.get("addr") or ""), "d": h.get("win") or h.get("r_b") or "", "t": ts})
    out.sort(key=lambda x: x["d"], reverse=True)
    return out

CALC_JS = r"""<script>(function(){
var $=function(i){return document.getElementById(i)},today=new Date();
function yrs(a,b){return (b-a)/31557600000}
function dt(v){return v?new Date(v+'T00:00:00'):null}
function addY(d,n){var x=new Date(d);x.setFullYear(x.getFullYear()+n);return x}
function show(){var m=$('mar').value;$('mdw').hidden=(m!=='y');$('spw').hidden=(m!=='y');var h=$('own').value;$('sdw').hidden=(h!=='sold');}
function calc(){
 var bd=dt($('bd').value),md=$('mar').value==='y'?dt($('md').value):null,own=$('own').value,sd=dt($('sd').value),jd=dt($('jd').value);
 var nh=0,nhy=0,msg=[];
 if(own==='own'){nh=0;msg.push('현재 집을 가지고 있으면 무주택 기간은 0점입니다. (소형·저가 주택 예외는 공고문 확인)')}
 else if(!bd){msg.push('생년월일의 년·월을 골라 주세요.')}
 else{var s=addY(bd,30);if(md&&md<s)s=md;if(own==='sold'&&sd&&sd>s)s=sd;
  if(s>today){nh=0;msg.push('만 30세 전 미혼이면 무주택 기간은 0점입니다. 결혼하면 혼인신고일부터 셉니다.')}
  else{nhy=yrs(s,today);nh=nhy<1?2:Math.min(32,2*(Math.floor(nhy)+1))}}
 var dep=($('mar').value==='y'&&$('sp').checked?1:0)+(+$('ch').value||0)+(+$('pa').value||0);
 var dp=Math.min(35,5+5*dep);
 var jp=0,jy=0;if(jd){jy=yrs(jd,today);jp=jy<0.5?1:(jy<1?2:Math.min(17,Math.floor(jy)+2))}else msg.push('청약통장 가입일의 년·월을 골라 주세요.');
 var tot=nh+dp+jp;
 $('r_nh').textContent=nh;$('r_dp').textContent=dp;$('r_jp').textContent=jp;$('r_tot').textContent=tot;
 $('r_nhd').textContent=own==='own'?'유주택':(nhy?Math.floor(nhy)+'년 '+Math.floor((nhy%1)*12)+'개월':'-');
 $('r_dpd').textContent=dep+'명';$('r_jpd').textContent=jd?Math.floor(jy)+'년 '+Math.floor((jy%1)*12)+'개월':'-';
 $('bar').style.width=(tot/84*100)+'%';$('msg').innerHTML=msg.map(function(x){return '<li>'+x+'</li>'}).join('');
 prio(jy);$('res').hidden=false;match(tot);
 try{localStorage.setItem('vo_gajeom',JSON.stringify({bd:$('bd').value,mar:$('mar').value,md:$('md').value,own:$('own').value,sd:$('sd').value,sp:$('sp').checked,ch:$('ch').value,pa:$('pa').value,jd:$('jd').value,rg:$('rg').value,dp:$('dp').value}))}catch(e){}
}
function prio(jy){var rg=$('rg').value,dp=+$('dp').value||0,box=$('p1');if(!rg){box.innerHTML='';return}
 var A=['서울','부산'],B=['인천','대구','광주','대전','울산'],cap=['서울','인천','경기'];
 var t=A.indexOf(rg)>-1?[300,600,1000,1500]:(B.indexOf(rg)>-1?[250,400,700,1000]:[200,300,400,500]);
 var lab=['전용 85㎡ 이하','102㎡ 이하','135㎡ 이하','모든 면적'],need=cap.indexOf(rg)>-1?1:0.5;
 var rows=lab.map(function(l,i){var ok=dp>=t[i];return '<tr><td>'+l+'</td><td>'+t[i].toLocaleString()+'만원</td><td>'+(ok?'<b class="ok">충족</b>':'<b class="no">'+(t[i]-dp).toLocaleString()+'만원 부족</b>')+'</td></tr>'}).join('');
 var per=jy>=need?'<b class="ok">충족</b> ('+(need===1?'수도권 1년':'비수도권 6개월')+' 이상)':'<b class="no">부족</b> ('+(need===1?'수도권은 1년':'비수도권은 6개월')+' 필요)';
 box.innerHTML='<h3>민영주택 1순위 확인 ('+rg+' 거주 기준)</h3><table class="tbl"><thead><tr><th>신청 가능 면적</th><th>필요 예치금</th><th>내 통장('+dp.toLocaleString()+'만원)</th></tr></thead><tbody>'+rows+'</tbody></table>'+
 '<p>청약통장 가입 기간: '+per+'</p><p class="muted">예치금은 단지가 있는 곳이 아니라 <b>내 주민등록 주소</b> 기준이며, 입주자모집공고일까지 채우면 됩니다. 투기과열지구·조정대상지역 단지는 가입 2년 이상·세대주 등 조건이 더 붙습니다. 공공분양(국민주택)은 예치금 대신 납입 횟수·납입 인정 금액으로 봅니다.</p>';}
var DATA=null;
function match(tot){var box=$('mt');if(!DATA){fetch('/data/scores.json').then(function(r){return r.json()}).then(function(j){DATA=j.items||[];match(tot)}).catch(function(){box.innerHTML='<p class="muted">당첨 가점 자료를 불러오지 못했습니다.</p>'});return}
 var sd=$('fs').value,rows=[];
 DATA.forEach(function(d){if(sd&&d.s!==sd)return;d.t.forEach(function(t){if(t[1]<=tot)rows.push([d,t])})});
 rows.sort(function(a,b){return b[1][1]-a[1][1]});
 var near=[];DATA.forEach(function(d){if(sd&&d.s!==sd)return;d.t.forEach(function(t){if(t[1]>tot&&t[1]<=tot+5)near.push([d,t])})});near.sort(function(a,b){return a[1][1]-b[1][1]});
 function li(x){return '<li><a href="/danji/'+x[0].id+'/"><b>'+x[0].n+'</b><span>'+x[0].s+' · '+x[0].a+' · '+x[1][0]+'타입 최저 '+x[1][1]+'점 (평균 '+x[1][2]+')</span></a></li>'}
 var seen={},top=[];rows.forEach(function(x){if(!seen[x[0].id]&&top.length<12){seen[x[0].id]=1;top.push(x)}});
 var s2={},nr=[];near.forEach(function(x){if(!s2[x[0].id]&&nr.length<8){s2[x[0].id]=1;nr.push(x)}});
 box.innerHTML='<h3>내 점수('+tot+'점)라면 당첨권이었던 최근 단지</h3><p class="muted">해당지역 최저 당첨 가점이 '+tot+'점 이하였던 단지입니다.</p>'+(top.length?'<ul class="gl mt">'+top.map(li).join('')+'</ul>':'<p class="muted">조건에 맞는 단지가 없습니다. 추첨제·특별공급·무순위를 확인해 보세요.</p>')+
 (nr.length?'<h3>조금만 더 (최저 가점이 내 점수보다 1~5점 높았던 단지)</h3><ul class="gl mt">'+nr.map(li).join('')+'</ul>':'');}
document.querySelectorAll('.ymd-s').forEach(function(g){var h=$(g.dataset.for),q=function(p){return g.querySelector('[data-p='+p+']')};
 function sync(){var y=q('y').value,m=q('m').value,d=q('d').value||'01';h.value=(y&&m)?y+'-'+m+'-'+d:''}
 g.addEventListener('change',sync);g._set=function(v){if(!v)return;var a=v.split('-');q('y').value=a[0];q('m').value=a[1];q('d').value=a[2]||'01';sync()}});
function setD(i,v){var g=document.querySelector('.ymd-s[data-for='+i+']');if(g&&g._set)g._set(v)}
['mar','own'].forEach(function(i){$(i).addEventListener('change',show)});
$('cf').addEventListener('submit',function(e){e.preventDefault();calc()});$('fs').addEventListener('change',function(){if(!$('res').hidden)calc()});
try{var v=JSON.parse(localStorage.getItem('vo_gajeom')||'null');if(v){Object.keys(v).forEach(function(k){var el=$(k);if(!el)return;if(el.type==='checkbox')el.checked=v[k];else if(el.type==='hidden')setD(k,v[k]);else el.value=v[k]});show();}}catch(e){}
show();})();</script>"""

def ymd(i, label, y_hi, y_lo, required=False, wrap_id="", hidden=False):
    ys = "".join(f'<option value="{y}">{y}년</option>' for y in range(y_hi, y_lo - 1, -1))
    ms = "".join(f'<option value="{m:02d}">{m}월</option>' for m in range(1, 13))
    ds = "".join(f'<option value="{d:02d}">{d}일</option>' for d in range(1, 32))
    return (f'<div class="ymd"{f' id="{wrap_id}"' if wrap_id else ""}{" hidden" if hidden else ""}><span class="ymd-l">{label}</span><div class="ymd-s" data-for="{i}">'
            f'<select aria-label="{label} 년" data-p="y"><option value="">년</option>{ys}</select>'
            f'<select aria-label="{label} 월" data-p="m"><option value="">월</option>{ms}</select>'
            f'<select aria-label="{label} 일" data-p="d"><option value="">일</option>{ds}</select></div>'
            f'<input type="hidden" id="{i}"></div>')

def calc_page(all_h, updated):
    rows = score_rows(list(all_h) + [h for h in ARCHIVE if h["id"] not in {x["id"] for x in all_h}])
    _save("scores.json", {"updated": updated, "items": rows})
    sido = "".join(f'<option value="{esc(s)}">{esc(s)}</option>' for s, _ in G.SIDO)
    opt = lambda n: "".join(f'<option value="{i}">{i}명</option>' for i in range(n + 1))
    faq = [("청약 가점은 몇 점 만점인가요?", "84점 만점입니다. 무주택 기간 32점, 부양가족 수 35점, 청약통장 가입 기간 17점으로 구성됩니다."),
           ("무주택 기간은 언제부터 세나요?", "만 30세가 되는 날과 혼인신고일 중 빠른 날부터 셉니다. 그 뒤에 집을 처분했다면 마지막으로 무주택자가 된 날부터 셉니다."),
           ("부양가족에는 누가 들어가나요?", "같은 세대의 배우자, 자녀, 그리고 3년 이상 같은 주민등록표에 있는 직계존속(부모 등)이 들어갑니다. 본인은 빼고 셉니다."),
           ("청약통장에 얼마가 있어야 1순위인가요?", "민영주택은 주민등록 주소 기준으로 예치금이 필요합니다. 전용 85㎡ 이하 기준 서울·부산 300만 원, 그 밖의 광역시 250만 원, 그 밖의 시·군 200만 원이며, 면적이 커질수록 금액이 올라갑니다."),
           ("계산 결과가 청약홈과 다르면 어떻게 하나요?", "이 계산기는 참고용입니다. 청약 신청 전 청약홈의 가점 계산기와 해당 단지 입주자모집공고 기준으로 반드시 다시 확인하세요.")]
    body = (f'<header class="ph"><p class="cat">TOOL</p><h1>청약 가점 계산기</h1><p class="lead">생년월일, 결혼, 주택 소유, 가족, 청약통장 가입일만 넣으면 내 청약 가점(84점 만점)을 바로 계산하고, '
            f'<b>내 점수로 당첨이 나왔던 최근 단지</b>까지 찾아드립니다. 입력한 정보는 서버로 보내지 않고 이 기기 안에서만 계산합니다.</p></header>'
            '<form id="cf" class="calcf"><div class="cg">'
            + ymd("bd", "생년월일", G.TODAY.year - 18, 1935) +
            '<label>결혼 여부<select id="mar"><option value="n">미혼</option><option value="y">기혼</option></select></label>'
            + ymd("md", "혼인신고일", G.TODAY.year, 1960, wrap_id="mdw", hidden=True) +
            '<label>주택 소유<select id="own"><option value="none">무주택 (집을 가져본 적 없음)</option><option value="sold">무주택 (예전에 있었지만 처분함)</option><option value="own">현재 집이 있음</option></select></label>'
            + ymd("sd", "집을 처분한 날", G.TODAY.year, 1970, wrap_id="sdw", hidden=True) +
            '<label id="spw" hidden class="chk"><input type="checkbox" id="sp" checked> 배우자 (부양가족에 포함)</label>'
            f'<label>자녀 수 (미혼 자녀)<select id="ch">{opt(6)}</select></label>'
            f'<label>3년 이상 같이 사는 부모·조부모<select id="pa">{opt(4)}</select></label>'
            + ymd("jd", "청약통장 가입일", G.TODAY.year, 1977) +
            f'<label>사는 곳(주민등록 주소)<select id="rg"><option value="">선택 안 함</option>{sido}</select></label>'
            '<label>청약통장 예치금(잔액, 만원)<input type="number" id="dp" inputmode="numeric" min="0" step="10" placeholder="예: 300"></label>'
            '</div><button class="pbtn" type="submit">내 가점 계산하기</button></form>'
            '<section id="res" class="calcr" hidden aria-live="polite"><div class="ctot"><small>내 청약 가점</small><b><span id="r_tot">0</span><i>/ 84점</i></b><div class="cbar"><span id="bar"></span></div></div>'
            '<table class="tbl"><thead><tr><th>항목</th><th>내 상황</th><th>점수</th><th>만점</th></tr></thead><tbody>'
            '<tr><td>무주택 기간</td><td id="r_nhd">-</td><td><b id="r_nh">0</b></td><td>32</td></tr>'
            '<tr><td>부양가족 수</td><td id="r_dpd">-</td><td><b id="r_dp">0</b></td><td>35</td></tr>'
            '<tr><td>청약통장 가입 기간</td><td id="r_jpd">-</td><td><b id="r_jp">0</b></td><td>17</td></tr></tbody></table>'
            '<ul class="cmsg" id="msg"></ul><div id="p1"></div>'
            f'<p><label>지역 <select id="fs"><option value="">전국</option>{sido}</select></label></p><div id="mt"></div>'
            '<div class="consult"><h2>매주 청약 일정 받기</h2><p>내 점수에 맞는 단지가 언제 나올지 놓치지 않도록, 매주 청약 일정을 카톡으로 보내드립니다.</p>'
            f'<div class="kch"><a class="kch-btn" href="{G.KAKAO_CH}" rel="noopener">카카오톡으로 매주 청약 일정 받기</a></div></div></section>'
            '<h2>1순위·부적격 자가 체크</h2><ul class="check">'
            '<li>투기과열지구·조정대상지역 단지는 <b>세대주</b>만 1순위로 신청할 수 있습니다.</li>'
            '<li>최근 5년 안에 세대원 중 누구라도 다른 주택에 당첨됐다면 규제지역 1순위가 제한됩니다.</li>'
            '<li>세대가 2주택 이상이면 1순위 신청이 제한됩니다.</li>'
            '<li>부모님을 부양가족으로 넣으려면 3년 이상 같은 주민등록표에 올라 있어야 합니다.</li>'
            '<li>가점을 실제보다 높게 넣으면 당첨 후 <b>부적격</b>으로 취소되고 일정 기간 청약이 막힙니다.</li></ul>'
            '<p>자세한 기준: <a href="/guide/cheongyak-gajeom-calc/">청약 가점 계산법</a> · <a href="/guide/cheongyak-1st-priority/">1순위 조건</a> · <a href="/guide/special-supply-types/">특별공급 종류</a></p>'
            '<section class="faq"><h2>자주 묻는 질문</h2>' + "".join(f"<details><summary>{esc(a)}</summary><p>{esc(b)}</p></details>" for a, b in faq) + '</section>'
            f'<p class="muted">계산 기준: 주택공급에 관한 규칙 가점제 기준(오늘 날짜 기준). 참고용이며 실제 자격은 청약홈과 입주자모집공고를 확인하세요. 단지별 당첨 가점: 한국부동산원 청약홈 공공데이터 · 기준일 {updated}</p>'
            + CALC_JS)
    ld = [{"@context": "https://schema.org", "@type": "WebPage", "name": "청약 가점 계산기", "dateModified": updated, "inLanguage": "ko-KR",
           "abstract": "무주택 기간·부양가족 수·청약통장 가입 기간으로 청약 가점(84점 만점)을 계산하고, 그 점수로 당첨이 나왔던 최근 분양 단지를 찾아주는 계산기",
           "isPartOf": {"@type": "WebSite", "name": "VISIT ONE 비지트원", "url": G.SITE + "/"}},
          {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": a, "acceptedAnswer": {"@type": "Answer", "text": b}} for a, b in faq]}]
    url = kpage("/청약가점계산기/", f"청약 가점 계산기 {G.TODAY.year} | 84점 만점 내 점수 바로 계산 · 당첨 가능 단지",
                "청약 가점 계산기: 무주택 기간, 부양가족 수, 청약통장 가입 기간으로 내 가점(84점 만점)을 바로 계산하고, 내 점수로 당첨이 나왔던 최근 아파트 분양 단지를 찾아보세요.",
                body, [("청약 가점 계산기", "/청약가점계산기/")], ld, updated)
    return [(url, "0.9", "daily")]


# ── 추천분양 (제휴 현장 모음) ── index.html의 SITES 목록을 그대로 읽어서 만든다
SIDO_ORDER = ["서울", "경기", "인천", "부산", "대구", "광주", "대전", "울산", "세종", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"]

def load_sites():
    s = open(os.path.join(G.ROOT, "index.html"), encoding="utf-8").read()
    i = s.find("const SITES = ["); j = s.find("];", i)
    js = s[i + len("const SITES = "):j + 1]
    js = re.sub(r'(?m)([,\[{\]}])[ \t]*//.*$', r'\1', js)
    js = re.sub(r'(?m)^[ \t]*//.*$', "", js)
    js = re.sub(r'(?m)^(\s*)(\w+):', r'\1"\2":', js)
    js = re.sub(r',(\s*[\]}])', r'\1', js)
    return json.loads(js)

def _kind(t):
    if "오피스텔" in t: return "오피스텔"
    if "지역주택조합" in t: return "지역주택조합"
    if "도시형" in t: return "도시형생활주택"
    return "아파트"

RC_CSS = """<style>
.rc{--ink:#0c0c0d;--gold:#c2a46d;--gold2:#d9c08e;--goldd:#9c7f48;--ivory:#f5f1e8;--paper:#fbf9f4;--muted:#6d6a64;--lined:#ddd5c4}
.rc-hero{margin:0 calc(50% - 50vw) 0;padding:64px max(22px,calc(50vw - 560px)) 56px;background:radial-gradient(ellipse at 75% 20%,#1f1c17 0%,#0c0c0d 62%);color:var(--ivory);position:relative}
.rc-hero:after{content:"";position:absolute;inset:18px max(10px,calc(50vw - 580px));border:1px solid rgba(194,164,109,.22);pointer-events:none}
.rc-k{display:flex;align-items:center;gap:14px;font-size:12px;letter-spacing:.38em;color:var(--gold);margin-bottom:18px}
.rc-k:before{content:"";width:42px;height:1px;background:var(--gold)}
.rc-hero h1{font-family:"Noto Serif KR",serif;font-weight:500;font-size:clamp(30px,4vw,46px);line-height:1.3;margin:0 0 14px;color:var(--ivory);letter-spacing:-.01em}
.rc-hero h1 em{font-style:normal;color:var(--gold2)}
.rc-hero p{color:#b9b3a6;font-size:15.5px;line-height:1.8;max-width:620px;margin:0}
.rc-st{display:flex;gap:0;margin-top:34px}
.rc-st div{padding:2px 28px;border-left:1px solid rgba(194,164,109,.3)}.rc-st div:first-child{padding-left:0;border-left:0}
.rc-st b{display:block;font-family:"Cormorant Garamond",serif;font-weight:500;font-size:48px;line-height:1;color:var(--gold2)}
.rc-st span{font-size:12.5px;letter-spacing:.12em;color:#8e8a82}
.rc-bar{display:flex;flex-wrap:wrap;align-items:flex-end;gap:10px 30px;margin:40px 0 8px;border-bottom:1px solid var(--lined)}
.rc-f{display:flex;gap:24px;align-items:flex-end;overflow-x:auto;-webkit-overflow-scrolling:touch}
.rc-f b{font-size:11.5px;letter-spacing:.2em;color:var(--goldd);padding-bottom:16px;flex:none}
.rc-f button{background:none;border:0;padding:0 0 15px;cursor:pointer;font:inherit;font-size:14.5px;letter-spacing:.04em;color:var(--muted);position:relative;flex:none;white-space:nowrap}
.rc-f button:hover{color:var(--ink)}
.rc-f button[aria-pressed="true"]{color:var(--ink);font-weight:700}
.rc-f button[aria-pressed="true"]:after{content:"";position:absolute;left:0;right:0;bottom:-1px;height:2px;background:var(--goldd)}
.rc-f button i{font-style:normal;font-family:"Cormorant Garamond",serif;font-size:14px;color:var(--goldd);margin-left:4px;vertical-align:super;line-height:0}
.rc-unit{margin-left:auto;margin-bottom:10px;background:none;border:1px solid var(--goldd);color:var(--goldd);padding:7px 16px;font:inherit;font-size:12.5px;letter-spacing:.12em;cursor:pointer;flex:none}
.rc-unit:hover{background:var(--goldd);color:#fff}
.rc-g{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;margin:30px 0 10px}
.rc-c{background:#fff;border:1px solid var(--lined);display:flex;flex-direction:column;transition:transform .4s,box-shadow .4s}
.rc-c:hover{transform:translateY(-6px);box-shadow:0 30px 60px -30px rgba(0,0,0,.25)}
.rc-ph{position:relative;display:block;aspect-ratio:16/10;overflow:hidden;background:#151517}
.rc-ph img{width:100%;height:100%;object-fit:cover;display:block;transition:transform 1.2s cubic-bezier(.2,.7,.2,1)}
.rc-c:hover .rc-ph img{transform:scale(1.05)}
.rc-ph .st{position:absolute;top:18px;left:18px;border-radius:0;line-height:1.4;font-size:11px;letter-spacing:.2em;padding:7px 13px;background:var(--ink);color:var(--gold2)}
.rc-ph .st:before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;background:#7bd389;margin-right:8px;vertical-align:middle;box-shadow:0 0 0 3px rgba(123,211,137,.2)}
.rc-ph .hl{position:absolute;top:18px;right:18px;border-radius:0;line-height:1.4;font-size:11px;letter-spacing:.12em;padding:7px 13px;background:var(--gold);color:var(--ink);font-weight:500;max-width:58%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rc-ph .no{position:absolute;right:18px;bottom:8px;font-family:"Cormorant Garamond",serif;font-size:52px;line-height:1;color:rgba(255,255,255,.88)}
.rc-bd{padding:22px 22px 20px;display:flex;flex-direction:column;flex:1}
.rc-ty{font-size:11.5px;letter-spacing:.22em;color:var(--goldd)}
.rc-bd h2{font-family:"Noto Sans KR",sans-serif;font-weight:700;font-size:21px;line-height:1.4;margin:8px 0 4px;color:var(--ink)}
.rc-bd h2 a{color:inherit;text-decoration:none}
.rc-ad{font-size:13.5px;color:var(--muted)}
.rc-dl{display:grid;grid-template-columns:repeat(3,1fr);margin:16px 0;border-top:1px solid var(--lined);border-bottom:1px solid var(--lined)}
.rc-dl div{padding:10px 4px;text-align:center}.rc-dl div+div{border-left:1px solid var(--lined)}
.rc-dl dt{font-size:11.5px;color:var(--muted);letter-spacing:.08em}
.rc-dl dd{margin:2px 0 0;font-family:"Noto Serif KR",serif;font-size:15px;color:var(--ink)}
.rc-tg{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:18px}
.rc-tg span{font-size:12.5px;color:var(--ink);background:var(--ivory);padding:5px 11px}
.rc-tg span:first-child{background:var(--ink);color:var(--gold2)}
.rc-ac{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:auto}
.rc-ac a{display:flex;align-items:center;justify-content:center;padding:14px 8px;font-size:13.5px;letter-spacing:.1em;border:1px solid var(--ink);color:var(--ink);background:#fff;text-decoration:none;transition:all .25s}
.rc-ac a:hover{background:var(--ivory)}
.rc-ac a.p{background:var(--ink);color:var(--gold2)}.rc-ac a.p:hover{background:#2a2a2d}
.rc-none{display:none;text-align:center;color:var(--muted);padding:50px 0;border:1px dashed var(--lined);margin-top:30px}
.rc-note{font-size:12.5px;color:#8e8a82;margin:22px 0 10px;line-height:1.8}
@media (max-width:1024px){.rc-g{grid-template-columns:repeat(2,1fr)}}
@media (max-width:640px){.rc-g{grid-template-columns:1fr}.rc-hero{padding:44px 22px 40px}.rc-hero:after{inset:10px}.rc-st div{padding:2px 18px}.rc-st b{font-size:38px}.rc-bar{gap:4px 20px}.rc-unit{margin:8px 0 10px}}
</style>"""

RC_JS = """<script>
(function(){
var st={sido:"",kind:""},cards=[].slice.call(document.querySelectorAll(".rc-c"));
function apply(){var n=0;cards.forEach(function(c){var ok=(!st.sido||c.dataset.sido===st.sido)&&(!st.kind||c.dataset.kind===st.kind);c.hidden=!ok;if(ok)n++;});
document.getElementById("rcNone").style.display=n?"none":"block";}
document.querySelectorAll(".rc-f[data-k]").forEach(function(g){var k=g.dataset.k;g.addEventListener("click",function(e){var b=e.target.closest("button");if(!b)return;
g.querySelectorAll("button").forEach(function(x){x.setAttribute("aria-pressed",x===b?"true":"false")});st[k]=b.dataset.v;apply();});});
var py=false,ub=document.getElementById("rcUnit");
ub.addEventListener("click",function(){py=!py;ub.textContent=py?"㎡로 보기":"평으로 보기";
document.querySelectorAll("[data-m2]").forEach(function(el){el.textContent=py?el.dataset.m2.replace(/\\d+(\\.\\d+)?/g,function(m){return Math.round(parseFloat(m)*0.3025)}).replace(/㎡/g,"평"):el.dataset.m2;});});
})();
</script>"""

def recommend_page(updated):
    sites = load_sites()
    sidos = [x["addr"].split()[0] for x in sites]
    kinds = [_kind(x["type"]) for x in sites]
    so = sorted(set(sidos), key=lambda s: SIDO_ORDER.index(s) if s in SIDO_ORDER else 99)
    ko = [k for k in ["아파트", "오피스텔", "지역주택조합", "도시형생활주택"] if k in kinds]
    chip = lambda k, opts, cnt: (f'<div class="rc-f" data-k="{k}" role="group" aria-label="{"지역" if k == "sido" else "유형"}"><b>{"REGION" if k == "sido" else "TYPE"}</b><button type="button" data-v="" aria-pressed="true">전체<i>{len(sites)}</i></button>'
                                 + "".join(f'<button type="button" data-v="{esc(o)}" aria-pressed="false">{esc(o)}<i>{cnt.count(o)}</i></button>' for o in opts) + '</div>')
    cards = []
    stl = {"open": "모집중", "soon": "오픈 예정", "closed": "마감"}
    for x, sd, kd in zip(sites, sidos, kinds):
        url = "/" + x["url"].lstrip("/")
        dl = "".join(f'<div><dt>{esc(a)}</dt><dd{(" data-m2=" + chr(34) + esc(b) + chr(34)) if "㎡" in b else ""}>{esc(b)}</dd></div>' for a, b in x.get("stats", [])[:3])
        cards.append(
            f'<article class="rc-c" data-sido="{esc(sd)}" data-kind="{esc(kd)}"><a class="rc-ph" href="{esc(url)}"><img src="/{esc(x["img"].lstrip("/"))}" alt="{esc(x["name"])}" loading="lazy">'
            f'<span class="st">{stl.get(x.get("status"), "모집중")}</span>' + (f'<span class="hl">{esc(x["highlight"])}</span>' if x.get("highlight") else "") + f'<span class="no">{len(cards) + 1:02d}</span></a>'
            f'<div class="rc-bd"><div class="rc-ty">{esc(x["type"])}</div><h2><a href="{esc(url)}">{esc(x["name"])}</a></h2>'
            f'<div class="rc-ad">{esc(x["addr"])}</div><dl class="rc-dl">{dl}</dl>'
            f'<div class="rc-tg">' + "".join(f"<span>{esc(t)}</span>" for t in x.get("tags", [])[:4]) + '</div>'
            f'<div class="rc-ac"><a href="{esc(url)}">현장 자세히 보기</a><a class="p" href="/?book={esc(x["id"])}#reserve">방문 예약</a></div></div></article>')
    body = (RC_CSS + '<div class="rc">'
            f'<section class="rc-hero"><div class="rc-k">RECOMMENDED</div><h1>지금 상담 가능한 <em>추천분양</em></h1>'
            '<p>비지트원이 직접 확인하고 소개하는 분양 현장입니다. 현장 자료를 살펴보고, 마음에 드는 현장은 홍보관 방문까지 바로 예약하세요.</p>'
            f'<div class="rc-st"><div><b>{len(sites)}</b><span>추천 현장</span></div><div><b>{len(so)}</b><span>지역</span></div><div><b>{len(ko)}</b><span>유형</span></div></div></section>'
            '<div class="rc-bar">' + chip("sido", so, sidos) + chip("kind", ko, kinds)
            + '<button type="button" id="rcUnit" class="rc-unit">평으로 보기</button></div>'
            + '<div class="rc-g">' + "".join(cards) + '</div><p class="rc-none" id="rcNone">조건에 맞는 현장이 없습니다. 다른 지역이나 유형을 선택해 보세요.</p>'
            + '<p class="rc-note">현장 정보는 사업 주체가 제공한 자료를 바탕으로 하며, 계약 조건은 홍보관 상담 시 최종 확인하세요. 새로 소개하는 현장이 앞에 표시됩니다.</p></div>'
            + RC_JS)
    ld = [{"@context": "https://schema.org", "@type": "ItemList", "name": "VISIT ONE 추천분양", "numberOfItems": len(sites),
           "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": x["name"], "url": G.SITE + "/" + x["url"].lstrip("/")} for i, x in enumerate(sites)]}]
    url = kpage("/추천분양/", f"추천분양 | 지금 상담 가능한 분양 현장 {len(sites)}곳",
                "비지트원이 직접 확인한 추천분양 현장 모음. 서울·경기·인천·충청·경남 아파트, 오피스텔 분양 현장의 세대수, 타입, 혜택을 한눈에 보고 홍보관 방문까지 바로 예약하세요.",
                body, [("추천분양", "/추천분양/")], ld, updated)
    return [(url, "0.9", "daily")]
