# -*- coding: utf-8 -*-
"""
main.py - 主调度脚本
用法示例：
  python main.py --limit 2 --dry-run            # 演练测试
  python main.py                                 # 默认纯翻译所有产品
  python main.py --seo --limit 5                 # 翻译+SEO优化5个产品
  python main.py --seo --locales es,fr           # 只翻译指定语言
  python main.py --product-ids 123,456           # 只翻译指定产品
"""
import argparse
import logging
import sys
import io
import time
from datetime import datetime

# 强制 UTF-8 输出（修复 Windows GBK 控制台乱码）
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from rich.console import Console
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from rich.panel import Panel

from config import settings
from config import store_manager
from shopify_sync import ShopifyClient
from translator import translate_product_fields
from seo_optimizer import seo_rewrite_product

console = Console(force_terminal=True)
SUPPORTED_RESOURCE_TYPES = {
    "PRODUCT", "COLLECTION", "PAGE", "BLOG", "ARTICLE", "SHOP_POLICY", "MENU"
}


# ─────────────────────────────────────────────
# 日志配置
# ─────────────────────────────────────────────

def setup_logging(level: str = "INFO"):
    import os
    os.makedirs("logs", exist_ok=True)
    log_format = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format=log_format,
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(
                f"logs/run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log",
                encoding="utf-8",
            ),
        ],
    )


logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
# 命令行参数
# ─────────────────────────────────────────────

def parse_args():
    parser = argparse.ArgumentParser(
        description="Shopify Multi-Language AI Translation Engine",
    )
    seo_group = parser.add_mutually_exclusive_group()
    seo_group.add_argument(
        "--seo", action="store_true",
        help="Enable SEO rewrite (uses Gemini to optimize titles and meta fields)",
    )
    seo_group.add_argument(
        "--no-seo", action="store_true",
        help="Disable SEO rewrite, translation only (faster)",
    )
    parser.add_argument("--store", type=str, default=None,
        help="Target store domain (required if multiple stores configured)")
    parser.add_argument("--locales", type=str, default=None,
        help="Target locales, comma-separated, e.g. es,fr,de")
    parser.add_argument("--product-ids", type=str, default=None,
        help="Only translate specific product IDs, comma-separated")
    parser.add_argument("--limit", type=int, default=None,
        help="Max number of products to process (for testing)")
    parser.add_argument("--skip-seo-ids", type=str, default=None,
        help="Skip SEO rewrite for these product IDs, comma-separated")
    parser.add_argument("--dry-run", action="store_true",
        help="Dry run: translate but do NOT push to Shopify")
    parser.add_argument("--force-translate", action="store_true",
        help="Re-translate content even when Shopify already has current translations")
    parser.add_argument("--admin-key", type=str, default=None,
        help=argparse.SUPPRESS)
    parser.add_argument("--resource-types", type=str, default="PRODUCT",
        help="Resource types to translate, comma-separated (e.g. PRODUCT,ARTICLE,PAGE,BLOG)")
    return parser.parse_args()


# ─────────────────────────────────────────────
# 产品处理
# ─────────────────────────────────────────────

def process_resource(
    node,
    client,
    target_locales,
    enable_seo,
    skip_seo_ids,
    dry_run,
    source_locale=None,
    force_translate=False,
):
    resource_id = node["resourceId"]
    content_items = node["translatableContent"]
    numeric_id = resource_id.split("/")[-1]
    resource_skip_seo = numeric_id in skip_seo_ids

    stats = {
        "resource_id": resource_id,
        "locales_success": [],
        "locales_failed": [],
        "locales_skipped": [],
    }

    for locale in target_locales:
        try:
            if force_translate:
                items_to_translate = content_items
            else:
                existing_translations = node.get(locale.replace("-", "_"), [])
                items_to_translate = [
                    item for item in content_items
                    if not any(
                        existing.get("key") == item["key"] and not existing.get("outdated")
                        for existing in existing_translations
                    )
                ]
            if not items_to_translate:
                stats["locales_skipped"].append(locale)
                logger.info(f"Skipped current translation: {numeric_id} [{locale}]")
                continue

            # Step 1: 翻译（带翻译记忆库支持）
            translations = translate_product_fields(
                items_to_translate, locale,
                store_domain=client.domain,
                source_locale=source_locale
            )

            # Step 2: SEO 重写（可选）
            if enable_seo and not resource_skip_seo:
                translations = seo_rewrite_product(translations, locale)

            # Step 3: 写回 Shopify
            if not dry_run:
                success = client.register_translations(resource_id, locale, translations)
                if success:
                    stats["locales_success"].append(locale)
                else:
                    stats["locales_failed"].append(locale)
            else:
                stats["locales_success"].append(locale)
                logger.info(f"[DRY RUN] Translated but not pushed: {numeric_id} [{locale}]")

        except Exception as e:
            logger.error(f"Failed: {resource_id} [{locale}]: {e}")
            stats["locales_failed"].append(locale)

    return stats


# ─────────────────────────────────────────────
# 主流程
# ─────────────────────────────────────────────

def run(args):
    # 获取所有店铺
    stores = store_manager.get_all_stores()
    if not stores:
        console.print("[bold red]错误: 没有找到任何店铺配置[/bold red]")
        sys.exit(1)

    # 选择目标店铺
    target_store = None
    if args.store:
        target_store = next((s for s in stores if s["domain"] == args.store), None)
        if not target_store:
            console.print(f"[bold red]错误: 找不到店铺 {args.store}[/bold red]")
            console.print("可用店铺: " + ", ".join([s["domain"] for s in stores]))
            sys.exit(1)
    else:
        if len(stores) == 1:
            target_store = stores[0]
        else:
            console.print("[bold red]错误: 有多个店铺配置，请使用 --store 参数指定[/bold red]")
            console.print("可用店铺: " + ", ".join([s["domain"] for s in stores]))
            sys.exit(1)

    # 启动信息
    console.print(Panel.fit(
        "[bold cyan]Shopify AI Translation Engine[/bold cyan]\n"
        f"Store: [green]{target_store['domain']}[/green] | "
        f"API: [green]{target_store['api_version']}[/green]",
        border_style="cyan",
    ))

    settings.validate()

    # CLI 默认仅翻译；SEO 必须显式通过 --seo 启用，以免意外调用外部 AI。
    enable_seo = args.seo
    if enable_seo and not (settings.OPENAI_API_KEY or settings.GEMINI_API_KEY or settings.GROQ_API_KEY):
        console.print("[bold red]错误: 使用 --seo 前请先配置 OpenAI、Gemini 或 Groq API Key[/bold red]")
        return 1

    seo_status = "[bold green]ON (AI SEO Rewrite)[/bold green]" if enable_seo else "[yellow]OFF (Translation Only)[/yellow]"
    console.print(f"SEO Rewrite: {seo_status}")
    if args.dry_run:
        console.print("[bold yellow]DRY RUN mode: will NOT write to Shopify[/bold yellow]")

    # 初始化 ShopifyClient
    client = ShopifyClient(
        domain=target_store["domain"],
        token=target_store["token"],
        api_version=target_store["api_version"]
    )

    # 获取语言
    console.print("\nFetching store locales from Shopify...")
    source_locale, all_target_locales = client.get_shop_locales()
    all_target_locales_keys = list(all_target_locales.keys())

    if args.locales:
        requested = set(args.locales.split(","))
        target_locales = [l for l in all_target_locales_keys if l in requested]
        if not target_locales:
            console.print(f"[red]ERROR: Locale(s) {requested} not found in store[/red]")
            sys.exit(1)
    else:
        target_locales = all_target_locales_keys

    console.print(f"Translating into [bold]{len(target_locales)}[/bold] languages: {', '.join(target_locales)}\n")

    # 过滤参数
    filter_ids = set(args.product_ids.split(",")) if args.product_ids else set()
    skip_seo_ids = set(args.skip_seo_ids.split(",")) if args.skip_seo_ids else set()
    resource_types = list(dict.fromkeys(
        value.strip().upper()
        for value in (args.resource_types or "PRODUCT").split(",")
        if value.strip()
    ))
    unsupported_types = sorted(set(resource_types) - SUPPORTED_RESOURCE_TYPES)
    if not resource_types or unsupported_types:
        detail = ", ".join(unsupported_types) if unsupported_types else "空列表"
        console.print(f"[bold red]错误: 不支持的翻译内容类型: {detail}[/bold red]")
        return 1

    total_success = 0
    total_failed = 0
    total_skipped = 0
    processed = 0
    start_time = time.time()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Processing resources...", total=args.limit)

        for res_type in resource_types:
            console.print(f"\n--- 处理资源类型: {res_type} ---")
            for node in client.iter_translatable_resources(res_type, target_locales):
                resource_id = node["resourceId"]
                numeric_id = resource_id.split("/")[-1]

                if filter_ids and numeric_id not in filter_ids:
                    continue

                progress.update(task, description=f"{res_type} {numeric_id} ({processed + 1})")
                logger.info(f"\n--- {res_type} {numeric_id} ({processed + 1}) ---")

                stats = process_resource(
                    node, client, target_locales, enable_seo, skip_seo_ids, args.dry_run,
                    source_locale=source_locale,
                    force_translate=args.force_translate,
                )

                total_success += len(stats["locales_success"])
                total_failed += len(stats["locales_failed"])
                total_skipped += len(stats["locales_skipped"])
                processed += 1
                progress.advance(task)

                if args.limit and processed >= args.limit:
                    console.print(f"\n[yellow]Reached --limit {args.limit}, stopping.[/yellow]")
                    break

            if args.limit and processed >= args.limit:
                break

    # 汇总报告
    elapsed = time.time() - start_time
    table = Table(title="Run Summary", border_style="cyan")
    table.add_column("Metric", style="bold")
    table.add_column("Value", style="green")
    table.add_row("Resources Processed", str(processed))
    table.add_row("Target Languages", str(len(target_locales)))
    table.add_row("Successful", str(total_success))
    table.add_row("Failed", f"[red]{total_failed}[/red]" if total_failed else "0")
    table.add_row("Skipped Current", str(total_skipped))
    table.add_row("SEO Rewrite", "ON" if enable_seo else "OFF")
    table.add_row("Dry Run", "YES" if args.dry_run else "NO")
    table.add_row("Elapsed", f"{elapsed:.1f}s")
    console.print(table)

    if total_failed:
        console.print(f"\n[yellow]WARNING: {total_failed} failure(s). Check logs/ for details.[/yellow]")
    else:
        console.print("\n[bold green]All done![/bold green]")
    return 1 if total_failed else 0


# ─────────────────────────────────────────────
# 入口点
# ─────────────────────────────────────────────

if __name__ == "__main__":
    args = parse_args()
    setup_logging(settings.LOG_LEVEL)

    sys.exit(run(args))
