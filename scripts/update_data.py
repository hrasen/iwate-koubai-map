import os
import re
import sys
import csv
import json
import hashlib
import argparse
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin
from collections import defaultdict

import pymupdf
import requests

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATA_DIR = os.path.join(ROOT, "data")
TEMPLATE_PATH = os.path.join(ROOT, "templates", "index.template.html")
INDEX_HTML_PATH = os.path.join(ROOT, "index.html")
LEGACY_PATH = os.path.join(DATA_DIR, "verified_legacy_lots.json")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
MAP_PATHS_JSON = os.path.join(DATA_DIR, "iwate_map_paths.json")
SUMMARY_JSON = os.path.join(DATA_DIR, "iwate_koubai_summary.json")
LOTS_CSV = os.path.join(DATA_DIR, "iwate_koubai_lots_H28_R8.csv")
REPORT_JSON = os.path.join(DATA_DIR, "last_update_report.json")

INDEX_URL = "https://www.pref.iwate.jp/sangyoukoyou/ringyou/kenyuurin/koubai/index.html"
JST = timezone(timedelta(hours=9))

# Years <= 2025 are closed historical archives already 100%-checksum verified (including scanned/CMap PDFs)
LOCKED_MAX_FY = 2025

BUREAUS = ["盛岡広域振興局", "県南広域振興局", "沿岸広域振興局", "県北広域振興局"]
SUBOFFICES = [
    {"name": "盛岡", "bureau": "盛岡広域振興局"},
    {"name": "奥州（県南本局）", "bureau": "県南広域振興局"},
    {"name": "花巻", "bureau": "県南広域振興局"},
    {"name": "遠野", "bureau": "県南広域振興局"},
    {"name": "一関", "bureau": "県南広域振興局"},
    {"name": "釜石（沿岸本局）", "bureau": "沿岸広域振興局"},
    {"name": "大船渡", "bureau": "沿岸広域振興局"},
    {"name": "宮古", "bureau": "沿岸広域振興局"},
    {"name": "岩泉", "bureau": "沿岸広域振興局"},
    {"name": "久慈（県北本局）", "bureau": "県北広域振興局"},
    {"name": "二戸", "bureau": "県北広域振興局"},
]


def fy_to_era(fy: int):
    if fy >= 2019:
        n = fy - 2018
        label = "令和元年度" if n == 1 else f"令和{n}年度"
        return f"R{n}", label
    n = fy - 1988
    return f"H{n}", f"平成{n}年度"


def era_label_to_fy(label: str):
    m = re.search(r"(令和|平成)(元|\d+)年度", label)
    if not m:
        return None
    era, num_s = m.group(1), m.group(2)
    n = 1 if num_s == "元" else int(num_s)
    return (2018 + n) if era == "令和" else (1988 + n)


def extract_cell_text(page, bbox):
    if bbox is None:
        return ""
    x0, y0, x1, y1 = bbox
    clip = pymupdf.Rect(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5)
    raw = page.get_text("rawdict", clip=clip)
    chars = []
    for b in raw.get("blocks", []):
        if b.get("type") != 0:
            continue
        for line in b.get("lines", []):
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    cx0, cy0, cx1, cy1 = ch["bbox"]
                    cx = (cx0 + cx1) / 2
                    cy = (cy0 + cy1) / 2
                    if x0 - 1 <= cx <= x1 + 1 and y0 - 1 <= cy <= y1 + 1:
                        chars.append((cy, cx0, ch["c"]))
    if not chars:
        return ""
    chars.sort(key=lambda t: (t[0], t[1]))
    lines = []
    cur = [chars[0]]
    for item in chars[1:]:
        if abs(item[0] - cur[0][0]) <= 4.5:
            cur.append(item)
        else:
            lines.append(cur)
            cur = [item]
    lines.append(cur)
    out_lines = []
    for ln in lines:
        ln.sort(key=lambda t: t[1])
        s = "".join(c for _, _, c in ln).strip()
        if s:
            out_lines.append(s)
    return "".join(out_lines)


def parse_float(s):
    s = (s or "").replace(",", "").replace(" ", "").replace("　", "").strip()
    m = re.search(r"\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def parse_int(s):
    s = (s or "").replace(",", "").replace(" ", "").replace("　", "").strip()
    m = re.search(r"\d+", s)
    return int(m.group(0)) if m else None


def normalize_office(raw_office):
    s = re.sub(r"\s+", "", raw_office or "").replace("（", "(").replace("）", ")")
    mapping = {
        "盛岡": ("盛岡広域振興局", "盛岡"),
        "県南": ("県南広域振興局", "奥州（県南本局）"),
        "奥州": ("県南広域振興局", "奥州（県南本局）"),
        "県南(奥州)": ("県南広域振興局", "奥州（県南本局）"),
        "花巻": ("県南広域振興局", "花巻"),
        "遠野": ("県南広域振興局", "遠野"),
        "一関": ("県南広域振興局", "一関"),
        "沿岸": ("沿岸広域振興局", "釜石（沿岸本局）"),
        "釜石": ("沿岸広域振興局", "釜石（沿岸本局）"),
        "沿岸(釜石)": ("沿岸広域振興局", "釜石（沿岸本局）"),
        "大船渡": ("沿岸広域振興局", "大船渡"),
        "宮古": ("沿岸広域振興局", "宮古"),
        "岩泉": ("沿岸広域振興局", "岩泉"),
        "県北": ("県北広域振興局", "久慈（県北本局）"),
        "久慈": ("県北広域振興局", "久慈（県北本局）"),
        "県北(久慈)": ("県北広域振興局", "久慈（県北本局）"),
        "二戸": ("県北広域振興局", "二戸"),
    }
    if s in mapping:
        return mapping[s]
    for k, v in mapping.items():
        if k in s:
            return v
    raise ValueError(f"Unknown office: '{raw_office}'")


def parse_pdf_bytes(fy: int, pdf_bytes: bytes):
    code, label = fy_to_era(fy)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    total_chars = sum(len(p.get_text("text").strip()) for p in doc)
    if total_chars < 80:
        doc.close()
        return None, "scanned_pdf"

    lots = []
    pdf_gt = None
    cur_round = cur_office = ""
    months_seen = []

    for page in doc:
        for tab in page.find_tables().tables:
            for row in tab.rows:
                cells = [extract_cell_text(page, c) for c in row.cells]
                if len(cells) < 17:
                    continue
                joined = "".join(cells)
                if "売払" in joined or "参加者数" in joined or "落札額" in joined:
                    continue
                if "合計" in cells[0] or "合計" in cells[1]:
                    pdf_gt = {
                        "count": parse_int(cells[3]),
                        "area": parse_float(cells[10]),
                        "amount": parse_int(cells[16]),
                    }
                    continue
                if cells[7] == "" and cells[15] == "":
                    continue

                if cells[0]:
                    cur_round = cells[0]
                    mm = re.search(r"(\d+)月", cur_round)
                    if mm:
                        months_seen.append(int(mm.group(1)))
                if cells[4]:
                    cur_office = cells[4]

                lot_no = cells[3]
                if lot_no and re.match(r"^\d+$", lot_no):
                    status_s = cells[15]
                    if status_s == "落":
                        area = parse_float(cells[10])
                        amount = parse_int(cells[16])
                        if area is None or amount is None:
                            doc.close()
                            return None, f"parse_error_lot_{lot_no}"
                        bureau, suboffice = normalize_office(cur_office)
                        lots.append({
                            "fy": fy,
                            "code": code,
                            "label": label,
                            "round": cur_round,
                            "lot_no": lot_no,
                            "bureau": bureau,
                            "suboffice": suboffice,
                            "district": cells[6],
                            "area_ha": round(area, 2),
                            "amount_yen": amount,
                        })
    doc.close()

    if not lots:
        return None, "no_lots_parsed"

    # Cross-check against PDF printed 合計 if present
    if pdf_gt:
        calc_cnt = len(lots)
        calc_area = round(sum(x["area_ha"] for x in lots), 2)
        calc_amt = sum(x["amount_yen"] for x in lots)
        if pdf_gt["amount"] is not None and calc_amt != pdf_gt["amount"]:
            return None, f"amount_mismatch({calc_amt}!={pdf_gt['amount']})"
        if pdf_gt["area"] is not None and abs(calc_area - pdf_gt["area"]) > 0.05:
            return None, f"area_mismatch({calc_area}!={pdf_gt['area']})"
        if pdf_gt["count"] is not None and calc_cnt != pdf_gt["count"]:
            return None, f"count_mismatch({calc_cnt}!={pdf_gt['count']})"

    note = ""
    if months_seen:
        last_m = max(months_seen)
        if last_m < 11:
            note = f"{last_m}月公売分まで"
    return {"lots": lots, "note": note}, "ok"


def discover_and_fetch_updates(state: dict, session: requests.Session):
    r = session.get(INDEX_URL, timeout=25)
    r.encoding = "utf-8"
    r.raise_for_status()

    art_m = re.search(r'<article id="content">(.*?)</article>', r.text, re.S)
    content = art_m.group(1) if art_m else r.text
    links = re.findall(r'<a[^>]+href="([^"]+\.html)"[^>]*>(.*?)</a>', content, re.I | re.S)

    discovered_pages = {}
    for href, txt in links:
        clean = re.sub(r"<[^>]+>", "", txt).strip()
        if "公売結果" in clean:
            fy = era_label_to_fy(clean)
            if fy and fy > LOCKED_MAX_FY:
                discovered_pages[fy] = urljoin(INDEX_URL, href)

    changes = []
    manual_alerts = []
    dynamic_lots_by_fy = {}
    notes_by_fy = dict(state.get("notes_by_fy", {}))
    cached_dynamic = state.get("dynamic_lots_by_fy", {})
    pdf_hashes = dict(state.get("pdf_hashes", {}))

    for fy, page_url in sorted(discovered_pages.items()):
        pr = session.get(page_url, timeout=25)
        pr.encoding = "utf-8"
        pr.raise_for_status()
        part_m = re.search(r'<article id="content">(.*?)</article>', pr.text, re.S)
        pcontent = part_m.group(1) if part_m else pr.text
        pdf_links = re.findall(r'<a[^>]+href="([^"]+\.pdf)"[^>]*>(.*?)</a>', pcontent, re.I | re.S)

        # Find the annual summary PDF ("落札物件一覧表" or "公売落札結果表")
        summary_pdf = None
        for href, txt in pdf_links:
            clean = re.sub(r"<[^>]+>", "", txt).strip()
            if "落札物件一覧表" in clean or "公売落札結果表" in clean:
                summary_pdf = (urljoin(page_url, href), clean)
                break
        if not summary_pdf and pdf_links:
            # Fallback to first PDF if annual naming changed
            href, txt = pdf_links[0]
            summary_pdf = (urljoin(page_url, href), re.sub(r"<[^>]+>", "", txt).strip())

        if not summary_pdf:
            continue

        pdf_url, pdf_title = summary_pdf
        pdf_r = session.get(pdf_url, timeout=30)
        pdf_r.raise_for_status()
        pdf_bytes = pdf_r.content
        sha = hashlib.sha256(pdf_bytes).hexdigest()
        fy_key = str(fy)

        if pdf_hashes.get(fy_key) == sha and fy_key in cached_dynamic:
            dynamic_lots_by_fy[fy_key] = cached_dynamic[fy_key]
            continue

        # New or modified PDF! Parse & verify
        parsed, status = parse_pdf_bytes(fy, pdf_bytes)
        if status != "ok":
            _, lbl = fy_to_era(fy)
            manual_alerts.append(f"{lbl}: {pdf_title} ({status}) -> {pdf_url}")
            # Keep previous cached lots for this year if available
            if fy_key in cached_dynamic:
                dynamic_lots_by_fy[fy_key] = cached_dynamic[fy_key]
            continue

        dynamic_lots_by_fy[fy_key] = parsed["lots"]
        notes_by_fy[fy_key] = parsed["note"]
        pdf_hashes[fy_key] = sha
        _, lbl = fy_to_era(fy)
        changes.append(f"{lbl}（{len(parsed['lots'])}件・{pdf_url.split('/')[-1]}）")

    new_state = {
        "pdf_hashes": pdf_hashes,
        "notes_by_fy": notes_by_fy,
        "dynamic_lots_by_fy": dynamic_lots_by_fy,
    }
    return new_state, changes, manual_alerts


def build_outputs(all_lots, notes_by_fy, updated_at_str):
    all_lots.sort(key=lambda x: (int(x["fy"]), int(x["lot_no"])))
    fys = sorted(set(int(x["fy"]) for x in all_lots))

    by_bureau = {}
    by_suboffice = {}
    years_meta = []

    for fy in fys:
        code, label = fy_to_era(fy)
        note = notes_by_fy.get(str(fy), "")
        years_meta.append({"fy": fy, "code": code, "label": label, "note": note})
        by_bureau[str(fy)] = {b: {"count": 0, "area_ha": 0.0, "amount_yen": 0} for b in BUREAUS}
        by_suboffice[str(fy)] = {s["name"]: {"count": 0, "area_ha": 0.0, "amount_yen": 0} for s in SUBOFFICES}

    for x in all_lots:
        fy_k = str(x["fy"])
        db = by_bureau[fy_k][x["bureau"]]
        db["count"] += 1
        db["area_ha"] = round(db["area_ha"] + float(x["area_ha"]), 2)
        db["amount_yen"] += int(x["amount_yen"])

        ds = by_suboffice[fy_k][x["suboffice"]]
        ds["count"] += 1
        ds["area_ha"] = round(ds["area_ha"] + float(x["area_ha"]), 2)
        ds["amount_yen"] += int(x["amount_yen"])

    summary_obj = {
        "updated_at": updated_at_str,
        "years": years_meta,
        "bureaus": BUREAUS,
        "suboffices": SUBOFFICES,
        "by_bureau": by_bureau,
        "by_suboffice": by_suboffice,
    }

    with open(SUMMARY_JSON, "w", encoding="utf-8") as f:
        json.dump(summary_obj, f, ensure_ascii=False, indent=2)

    with open(LOTS_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["fy", "code", "label", "round", "lot_no", "bureau", "suboffice", "district", "area_ha", "amount_yen"])
        w.writeheader()
        for x in all_lots:
            w.writerow({k: x[k] for k in w.fieldnames})

    # Inject into index.template.html -> index.html
    with open(MAP_PATHS_JSON, encoding="utf-8") as f:
        map_data = json.load(f)
    # Fine-tune 4 bureau label centers slightly for clean card placement
    map_data["bureau_centers"] = {
        "盛岡広域振興局": {"x": 168, "y": 230},
        "沿岸広域振興局": {"x": 328, "y": 318},
        "県北広域振興局": {"x": 268, "y": 98},
        "県南広域振興局": {"x": 176, "y": 438},
    }
    map_data["suboffice_centers"] = {
        "盛岡": {"x": 175, "y": 226},
        "宮古": {"x": 334, "y": 298},
        "釜石（沿岸本局）": {"x": 346, "y": 392},
        "岩泉": {"x": 316, "y": 212},
        "大船渡": {"x": 298, "y": 462},
        "久慈（県北本局）": {"x": 314, "y": 110},
        "花巻": {"x": 144, "y": 364},
        "遠野": {"x": 267, "y": 374},
        "一関": {"x": 195, "y": 518},
        "二戸": {"x": 212, "y": 96},
        "奥州（県南本局）": {"x": 160, "y": 452},
    }

    with open(TEMPLATE_PATH, encoding="utf-8") as f:
        tpl = f.read()

    html = tpl.replace("/*__MAP_DATA__*/", json.dumps(map_data, ensure_ascii=False))
    html = html.replace("/*__AUCTION_DATA__*/", json.dumps(summary_obj, ensure_ascii=False))
    with open(INDEX_HTML_PATH, "w", encoding="utf-8") as f:
        f.write(html)

    tot_cnt = len(all_lots)
    tot_area = round(sum(float(x["area_ha"]) for x in all_lots), 2)
    tot_amt = sum(int(x["amount_yen"]) for x in all_lots)
    return {
        "updated_at": updated_at_str,
        "year_range": f"{years_meta[0]['label']}〜{years_meta[-1]['label']}",
        "total_count": tot_cnt,
        "total_area_ha": f"{tot_area:,.2f}",
        "total_amount_yen": tot_amt,
        "total_amount_yen_fmt": f"{tot_amt:,}",
    }


def set_github_output(kv: dict):
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if not gh_out:
        return
    with open(gh_out, "a", encoding="utf-8") as f:
        for k, v in kv.items():
            f.write(f"{k}={v}\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="Rebuild outputs from local state without fetching web")
    parser.add_argument("--force-rebuild", action="store_true", help="Always rebuild HTML/JSON/CSV even if no PDF changed")
    args = parser.parse_args()

    with open(LEGACY_PATH, encoding="utf-8") as f:
        legacy_lots = json.load(f)

    state = {}
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)

    now_jst = datetime.now(JST).strftime("%Y-%m-%d")
    changes = []
    manual_alerts = []

    if not args.offline:
        session = requests.Session()
        session.headers.update({"User-Agent": "iwate-koubai-map-updater/1.0"})
        state, changes, manual_alerts = discover_and_fetch_updates(state, session)

    dynamic_lots = []
    for fy_k in sorted(state.get("dynamic_lots_by_fy", {}).keys()):
        dynamic_lots.extend(state["dynamic_lots_by_fy"][fy_k])

    all_lots = legacy_lots + dynamic_lots
    updated = len(changes) > 0
    needs_manual = len(manual_alerts) > 0

    if updated or args.force_rebuild or not os.path.exists(INDEX_HTML_PATH):
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        report = build_outputs(all_lots, state.get("notes_by_fy", {}), now_jst)
        report["detail"] = "更新対象: " + " / ".join(changes) if changes else "ベースライン構築"
        if manual_alerts:
            report["detail"] += " | 要手動確認: " + "; ".join(manual_alerts)
        with open(REPORT_JSON, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print("Rebuilt outputs:", json.dumps(report, ensure_ascii=False))
    else:
        print("No new updates detected on pref.iwate.jp.")

    summary_str = " / ".join(changes) if changes else ("; ".join(manual_alerts) if manual_alerts else "no changes")
    set_github_output({
        "updated": "true" if updated else "false",
        "needs_manual": "true" if needs_manual else "false",
        "summary": summary_str,
    })
    print(f"RESULT updated={updated} needs_manual={needs_manual} summary={summary_str}")


if __name__ == "__main__":
    main()
