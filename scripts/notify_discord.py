import os
import sys
import json
import requests


def main():
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook_url:
        print("DISCORD_WEBHOOK_URL is not set; skipping notification.")
        return

    page_url = os.environ.get("PAGE_URL", "https://hrasen.github.io/iwate-koubai-map/")
    updated = os.environ.get("UPDATED", "false").lower() == "true"
    needs_manual = os.environ.get("NEEDS_MANUAL", "false").lower() == "true"
    summary = os.environ.get("SUMMARY", "").strip()

    report_path = os.path.join(os.path.dirname(__file__), "..", "data", "last_update_report.json")
    report = {}
    if os.path.exists(report_path):
        with open(report_path, encoding="utf-8") as f:
            report = json.load(f)

    if needs_manual:
        title = "⚠️ 岩手県 公売結果マップ：画像PDFの更新を検知"
        desc = (
            f"岩手県HPで新しいPDFが公開されましたが、テキスト抽出できない画像PDFのため手動確認が必要です。\n"
            f"詳細: {summary or report.get('detail', '')}\n\n"
            f"🗺️ マップを見る: {page_url}"
        )
        color = 0xF59E0B
    elif updated:
        title = "🌲 岩手県 県有林産物公売結果マップを更新しました"
        desc = (
            f"{summary or report.get('detail', '最新データに更新されました。')}\n\n"
            f"📊 累計実績: {report.get('total_count', '-')}件 / "
            f"{report.get('total_area_ha', '-')} ha / "
            f"{report.get('total_amount_yen_fmt', '-')}円\n"
            f"🗺️ iPhone・iPad・PCから閲覧: {page_url}"
        )
        color = 0x10B981
    else:
        title = "🌲 岩手県 県有林産物公売結果マップ（リンク共有）"
        desc = (
            f"最新データ確認済み（更新なし）\n"
            f"📊 対象期間: {report.get('year_range', '平成28年度〜令和8年度')} "
            f"（累計 {report.get('total_count', '-')}件 / {report.get('total_area_ha', '-')} ha / "
            f"{report.get('total_amount_yen_fmt', '-')}円）\n"
            f"🗺️ iPhone・iPad・PCから閲覧: {page_url}"
        )
        color = 0x059669

    payload = {
        "content": f"**{title}**\n{page_url}",
        "embeds": [
            {
                "title": title,
                "description": desc,
                "url": page_url,
                "color": color,
                "footer": {"text": "出典：岩手県公式HP「公売情報」 / 自動更新チェック（毎月15日 9:00 JST）"},
            }
        ],
    }
    resp = requests.post(webhook_url, json=payload, timeout=20)
    resp.raise_for_status()
    print("Discord notification sent successfully:", resp.status_code)


if __name__ == "__main__":
    main()
