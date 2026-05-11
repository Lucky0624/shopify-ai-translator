# -*- coding: utf-8 -*-
"""
main.py - 主调度脚本
用法示例：
  python main.py --no-seo --limit 2 --dry-run   # 演练测试
  python main.py --no-seo                        # 纯翻译所有产品
  python main.py --seo --limit 5                 # 翻译+SEO优化5个产品
  python main.py --seo --locales es,fr           # 只翻译指定语言
  python main.py --no-seo --product-ids 123,456  # 只翻译指定产品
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
from shopify_sync import get_shop_locales, iter_translatable_products, register_translations
from translator import translate_product_fields
from seo_optimizer import seo_rewrite_product

console = Console(force_terminal=True)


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
    parser.add_argument("--admin-key", type=str, default=None,
        help="Admin key for authentication (default: from .env)")
    return parser.parse_args()


# ─────────────────────────────────────────────
# 鉴权
# ─────────────────────────────────────────────

def verify_admin_key(provided_key):
    key = provided_key or settings.ADMIN_KEY
    if key != settings.ADMIN_KEY:
        console.print("[bold red]AUTH FAILED: ADMIN_KEY incorrect[/bold red]")
        return False
    return True


# ─────────────────────────────────────────────
# 产品处理
# ─────────────────────────────────────────────

def process_product(product, target_locales, enable_seo, skip_seo_ids, dry_run):
    resource_id = product["resourceId"]
    content_items = product["translatableContent"]
    numeric_id = resource_id.split("/")[-1]
    product_skip_seo = numeric_id in skip_seo_ids

    stats = {
        "resource_id": resource_id,
        "locales_success": [],
        "locales_failed": [],
    }

    for locale in target_locales:
        try:
            # Step 1: 翻译
            translations = translate_product_fields(content_items, locale)

            # Step 2: SEO 重写（可选）
            if enable_seo and not product_skip_seo:
                translations = seo_rewrite_product(translations, locale)

            # Step 3: 写回 Shopify
            if not dry_run:
                success = register_translations(resource_id, locale, translations)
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
    # 启动信息
    console.print(Panel.fit(
        "[bold cyan]Shopify AI Translation Engine[/bold cyan]\n"
        f"Store: [green]{settings.SHOPIFY_STORE_DOMAIN}[/green] | "
        f"API: [green]{settings.SHOPIFY_API_VERSION}[/green]",
        border_style="cyan",
    ))

    settings.validate()

    # SEO 开关
    if args.seo:
        enable_seo = True
    elif args.no_seo:
        enable_seo = False
    else:
        enable_seo = settings.ENABLE_SEO_REWRITE

    seo_status = "[bold green]ON (Gemini SEO Rewrite)[/bold green]" if enable_seo else "[yellow]OFF (Translation Only)[/yellow]"
    console.print(f"SEO Rewrite: {seo_status}")
    if args.dry_run:
        console.print("[bold yellow]DRY RUN mode: will NOT write to Shopify[/bold yellow]")

    # 获取语言
    console.print("\nFetching store locales from Shopify...")
    source_locale, all_target_locales = get_shop_locales()

    if args.locales:
        requested = set(args.locales.split(","))
        target_locales = [l for l in all_target_locales if l in requested]
        if not target_locales:
            console.print(f"[red]ERROR: Locale(s) {requested} not found in store[/red]")
            sys.exit(1)
    else:
        target_locales = all_target_locales

    console.print(f"Translating into [bold]{len(target_locales)}[/bold] languages: {', '.join(target_locales)}\n")

    # 过滤参数
    filter_product_ids = set(args.product_ids.split(",")) if args.product_ids else set()
    skip_seo_ids = set(args.skip_seo_ids.split(",")) if args.skip_seo_ids else set()

    total_success = 0
    total_failed = 0
    processed = 0
    start_time = time.time()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Processing products...", total=args.limit)

        for product in iter_translatable_products():
            resource_id = product["resourceId"]
            numeric_id = resource_id.split("/")[-1]

            if filter_product_ids and numeric_id not in filter_product_ids:
                continue

            progress.update(task, description=f"Product {numeric_id} ({processed + 1})")
            logger.info(f"\n--- Product {numeric_id} ({processed + 1}) ---")

            stats = process_product(
                product, target_locales, enable_seo, skip_seo_ids, args.dry_run
            )

            total_success += len(stats["locales_success"])
            total_failed += len(stats["locales_failed"])
            processed += 1

            if args.limit and processed >= args.limit:
                console.print(f"\n[yellow]Reached --limit {args.limit}, stopping.[/yellow]")
                break

            progress.advance(task)

    # 汇总报告
    elapsed = time.time() - start_time
    table = Table(title="Run Summary", border_style="cyan")
    table.add_column("Metric", style="bold")
    table.add_column("Value", style="green")
    table.add_row("Products Processed", str(processed))
    table.add_row("Target Languages", str(len(target_locales)))
    table.add_row("Successful", str(total_success))
    table.add_row("Failed", f"[red]{total_failed}[/red]" if total_failed else "0")
    table.add_row("SEO Rewrite", "ON" if enable_seo else "OFF")
    table.add_row("Dry Run", "YES" if args.dry_run else "NO")
    table.add_row("Elapsed", f"{elapsed:.1f}s")
    console.print(table)

    if total_failed:
        console.print(f"\n[yellow]WARNING: {total_failed} failure(s). Check logs/ for details.[/yellow]")
    else:
        console.print("\n[bold green]All done![/bold green]")


# ─────────────────────────────────────────────
# 入口点
# ─────────────────────────────────────────────

if __name__ == "__main__":
    args = parse_args()
    setup_logging(settings.LOG_LEVEL)

    if not verify_admin_key(args.admin_key):
        sys.exit(1)

    run(args)
