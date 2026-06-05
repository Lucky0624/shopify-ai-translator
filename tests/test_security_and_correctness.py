import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class IsolatedProcessTestCase(unittest.TestCase):
    def run_script(self, script: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env.update(
                {
                    "PYTHONPATH": str(ROOT),
                    "SHOPIFY_STORE_DOMAIN": "",
                    "SHOPIFY_ACCESS_TOKEN": "",
                    "ADMIN_KEY": "strong-test-admin-key",
                    "CREDENTIAL_ENCRYPTION_KEY": "",
                    "GEMINI_API_KEY": "",
                    "GROQ_API_KEY": "",
                    "DEEPL_API_KEY": "",
                    "ENABLE_SEO_REWRITE": "false",
                }
            )
            result = subprocess.run(
                [sys.executable, "-c", textwrap.dedent(script)],
                cwd=tmp,
                env=env,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class WebSecurityTests(IsolatedProcessTestCase):
    def test_admin_routes_require_a_strong_header_key(self):
        self.run_script(
            f"""
            import asyncio
            import os
            import sys
            sys._MEIPASS = {str(ROOT)!r}
            os.environ["ADMIN_KEY"] = "ADMIN_KEY"
            import app
            from fastapi import HTTPException

            try:
                asyncio.run(app.verify_key("ADMIN_KEY"))
                raise AssertionError("weak default key was accepted")
            except HTTPException as exc:
                assert exc.status_code == 503

            app.settings.ADMIN_KEY = "strong-test-admin-key"
            protected = [
                route for route in app.app.routes
                if getattr(route, "path", "").startswith("/api/")
                and not getattr(route, "path", "").startswith("/api/setup/")
                and getattr(route, "path", "") != "/api/health"
                and getattr(route, "path", "") != "/api/shutdown"
            ]
            assert protected
            assert all(route.dependant.dependencies for route in protected)
            assert asyncio.run(app.health()) == {{"app": "ShopifyAI-Translator", "status": "ok"}}

            app.store_manager.get_all_stores = lambda: [{{
                "domain": "demo.myshopify.com",
                "token": "shpat_do_not_expose_prefix",
                "api_version": "2026-04",
            }}]
            response = asyncio.run(app.list_stores(True))
            assert response["stores"][0]["token"] == "********"
            """
        )

    def test_first_run_admin_key_can_be_created_only_locally_and_once(self):
        self.run_script(
            f"""
            import asyncio
            import os
            import sys
            from types import SimpleNamespace
            sys._MEIPASS = {str(ROOT)!r}
            os.environ["ADMIN_KEY"] = "ADMIN_KEY"
            import app
            from fastapi import HTTPException

            local_request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
            remote_request = SimpleNamespace(client=SimpleNamespace(host="203.0.113.5"))
            status = asyncio.run(app.setup_status())
            assert status["needs_admin_key_setup"] is True

            try:
                asyncio.run(app.setup_admin_key(
                    app.AdminKeySetup(admin_key="short-7"),
                    local_request,
                ))
                raise AssertionError("seven character key was accepted")
            except HTTPException as exc:
                assert exc.status_code == 400

            try:
                asyncio.run(app.setup_admin_key(
                    app.AdminKeySetup(admin_key="new-strong-admin-key"),
                    remote_request,
                ))
                raise AssertionError("remote setup was accepted")
            except HTTPException as exc:
                assert exc.status_code == 403

            result = asyncio.run(app.setup_admin_key(
                app.AdminKeySetup(admin_key="eight888"),
                local_request,
            ))
            assert result["status"] == "success"
            assert app.settings.ADMIN_KEY == "eight888"
            assert asyncio.run(app.setup_status())["needs_admin_key_setup"] is False

            try:
                asyncio.run(app.setup_admin_key(
                    app.AdminKeySetup(admin_key="replacement-admin-key"),
                    local_request,
                ))
                raise AssertionError("second bootstrap was accepted")
            except HTTPException as exc:
                assert exc.status_code == 409

            asyncio.run(app.update_settings(
                app.SettingsUpdate(ADMIN_KEY="changed*strong-admin-key"),
                True,
            ))
            assert app.settings.ADMIN_KEY == "changed*strong-admin-key"
            """
        )

    def test_shutdown_is_local_authenticated_after_setup_and_blocks_active_jobs(self):
        self.run_script(
            f"""
            import asyncio
            import sys
            from types import SimpleNamespace
            sys._MEIPASS = {str(ROOT)!r}
            import app
            from fastapi import HTTPException

            local_request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
            remote_request = SimpleNamespace(client=SimpleNamespace(host="203.0.113.5"))

            try:
                asyncio.run(app.shutdown_app(remote_request, "strong-test-admin-key"))
                raise AssertionError("remote shutdown was accepted")
            except HTTPException as exc:
                assert exc.status_code == 403

            try:
                asyncio.run(app.shutdown_app(local_request, "wrong-key"))
                raise AssertionError("unauthorized shutdown was accepted")
            except HTTPException as exc:
                assert exc.status_code == 401

            app.jobs["busy"] = SimpleNamespace(status="running")
            try:
                asyncio.run(app.shutdown_app(local_request, "strong-test-admin-key"))
                raise AssertionError("active job allowed shutdown")
            except HTTPException as exc:
                assert exc.status_code == 409
            """
        )


class CredentialTests(IsolatedProcessTestCase):
    def test_plaintext_token_is_migrated_and_admin_rotation_does_not_break_it(self):
        self.run_script(
            """
            import json
            from pathlib import Path

            Path("data").mkdir()
            Path("data/stores.json").write_text(
                json.dumps({"stores": [{
                    "domain": "demo.myshopify.com",
                    "token": "shpat_plaintext_token",
                    "api_version": "2024-01"
                }]}),
                encoding="utf-8",
            )

            from config import settings
            from config import store_manager
            from utils import crypto

            raw = json.loads(Path("data/stores.json").read_text(encoding="utf-8"))
            stored = raw["stores"][0]
            assert stored["encrypted"] is True
            assert stored["token"] != "shpat_plaintext_token"
            assert stored["api_version"] == settings.DEFAULT_SHOPIFY_API_VERSION
            assert store_manager.get_store("demo.myshopify.com")["token"] == "shpat_plaintext_token"

            settings.ADMIN_KEY = "rotated-admin-key-value"
            crypto._crypto_instance = None
            assert store_manager.get_store("demo.myshopify.com")["token"] == "shpat_plaintext_token"
            """
        )

    def test_job_history_does_not_persist_secrets(self):
        self.run_script(
            """
            from engine import TranslationJob
            from database import db

            TranslationJob("job-one", {
                "store_domain": "demo.myshopify.com",
                "store_token": "shpat_sensitive",
                "admin_key": "admin-secret",
                "locales": ["fr"],
            })
            config = db.get_job("job-one")["config"]
            assert "store_token" not in config
            assert "admin_key" not in config
            assert config["locales"] == ["fr"]
            """
        )


class TranslationFailureTests(IsolatedProcessTestCase):
    def test_provider_failure_is_not_registered_as_source_language_translation(self):
        self.run_script(
            """
            import translator

            translator.settings.DEEPL_API_KEY = ""
            translator._translate_via_google = lambda texts, locale: (_ for _ in ()).throw(RuntimeError("offline"))
            translator._translate_via_mymemory = lambda texts, locale, source_locale="en": (_ for _ in ()).throw(RuntimeError("offline"))

            item = {"key": "title", "value": "Source title", "digest": "digest", "locale": "en"}
            try:
                translator.translate_product_fields([item], "fr")
                raise AssertionError("source content was treated as a completed translation")
            except translator.TranslationUnavailableError:
                pass
            """
        )

    def test_html_translation_escapes_markup_and_propagates_failure(self):
        self.run_script(
            """
            from utils.html_parser import translate_html

            rendered = translate_html(
                '<p>Hello</p><script>alert("untouched")</script>',
                lambda texts: ["<strong>Bonjour</strong>"],
            )
            assert "&lt;strong&gt;Bonjour&lt;/strong&gt;" in rendered
            assert '<script>alert("untouched")</script>' in rendered

            try:
                translate_html(
                    "<p>Source</p>",
                    lambda texts: (_ for _ in ()).throw(RuntimeError("offline")),
                )
                raise AssertionError("HTML translation failure was swallowed")
            except RuntimeError as exc:
                assert str(exc) == "offline"
            """
        )


class JobReliabilityTests(IsolatedProcessTestCase):
    def test_web_jobs_validate_features_and_block_same_store_concurrency(self):
        self.run_script(
            f"""
            import asyncio
            import sys
            sys._MEIPASS = {str(ROOT)!r}
            import app
            from fastapi import HTTPException
            from pydantic import ValidationError

            app.settings.GEMINI_API_KEY = ""
            app.settings.GROQ_API_KEY = ""
            app.store_manager.get_store = lambda domain: {{
                "domain": "demo.myshopify.com",
                "token": "secret",
                "api_version": "2026-04",
            }}

            try:
                app.JobConfig(store_domain="demo.myshopify.com", resource_types=["UNKNOWN"])
                raise AssertionError("unsupported resource type was accepted")
            except ValidationError:
                pass

            try:
                asyncio.run(app.create_job(
                    app.JobConfig(store_domain="demo.myshopify.com", enable_seo=True),
                    True,
                ))
                raise AssertionError("SEO started without an AI provider key")
            except HTTPException as exc:
                assert exc.status_code == 400

            class DummyJob:
                def __init__(self, job_id, config):
                    self.job_id = job_id
                    self.config = config
                    self.status = "running"
                    self.logs = []
                    self.summary = {{}}
                def run(self, callback=None):
                    pass

            app.TranslationJob = DummyJob
            config = app.JobConfig(store_domain="demo.myshopify.com")
            asyncio.run(app.create_job(config, True))
            try:
                asyncio.run(app.create_job(config, True))
                raise AssertionError("concurrent store job was accepted")
            except HTTPException as exc:
                assert exc.status_code == 409
            """
        )

    def test_stopped_job_does_not_register_translation_after_inflight_work(self):
        self.run_script(
            """
            import engine

            calls = []
            events = []
            holder = {}

            class FakeClient:
                def __init__(self, domain, token, api_version):
                    self.domain = domain
                def get_shop_locales(self):
                    return "en", {"fr": "French"}
                def iter_translatable_resources(self, resource_type, locales):
                    yield {
                        "resourceId": "gid://shopify/Product/1",
                        "handle": "demo",
                        "translatableContent": [
                            {"key": "title", "value": "Title", "digest": "digest"}
                        ],
                        "fr": [],
                    }
                def register_translations(self, resource_id, locale, translations):
                    calls.append((resource_id, locale))
                    return True

            def stop_during_translation(*args, **kwargs):
                holder["job"].stop()
                return {"title": ("Bonjour", "digest")}

            engine.ShopifyClient = FakeClient
            engine.translate_product_fields = stop_during_translation
            job = engine.TranslationJob("job-stop", {
                "store_domain": "demo.myshopify.com",
                "store_token": "secret",
                "locales": ["fr"],
                "resource_types": ["PRODUCT"],
            })
            holder["job"] = job
            job._execute(events.append)
            assert job.status == "stopped"
            assert calls == []
            assert job.summary["resources_interrupted"] == 1
            product_done = next(event for event in events if event["type"] == "product_done")
            assert product_done["interrupted"] == ["fr"]

            early = engine.TranslationJob("job-stop-before-start", {
                "store_domain": "demo.myshopify.com",
                "store_token": "secret",
                "locales": ["fr"],
                "resource_types": ["PRODUCT"],
            })
            early.stop()
            early._execute()
            assert early.status == "stopped"
            assert calls == []
            """
        )

    def test_dry_run_is_labeled_and_does_not_register_translation(self):
        self.run_script(
            """
            import engine

            calls = []
            events = []

            class FakeClient:
                def __init__(self, domain, token, api_version):
                    self.domain = domain
                def get_shop_locales(self):
                    return "en", {"fr": "French"}
                def iter_translatable_resources(self, resource_type, locales):
                    yield {
                        "resourceId": "gid://shopify/Product/2",
                        "handle": "demo",
                        "translatableContent": [
                            {"key": "title", "value": "Title", "digest": "digest"}
                        ],
                        "fr": [],
                    }
                def register_translations(self, *args):
                    calls.append(args)
                    return True

            engine.ShopifyClient = FakeClient
            engine.translate_product_fields = lambda *args, **kwargs: {
                "title": ("Bonjour", "digest")
            }
            job = engine.TranslationJob("job-dry-run", {
                "store_domain": "demo.myshopify.com",
                "store_token": "secret",
                "locales": ["fr"],
                "resource_types": ["PRODUCT"],
                "dry_run": True,
            })
            job._execute(events.append)
            product_done = next(event for event in events if event["type"] == "product_done")
            assert product_done["dry_run"] is True
            assert "演练成功" in product_done["message"]
            assert calls == []
            """
        )

    def test_translation_usage_is_attributed_to_the_task_and_persisted(self):
        self.run_script(
            """
            import engine
            from database import db
            from utils.stats_tracker import add_usage, get_all_usage

            class FakeClient:
                def __init__(self, domain, token, api_version):
                    self.domain = domain
                def get_shop_locales(self):
                    return "en", {"fr": "French"}
                def iter_translatable_resources(self, resource_type, locales):
                    yield {
                        "resourceId": "gid://shopify/Product/usage",
                        "handle": "demo",
                        "translatableContent": [
                            {"key": "title", "value": "Title", "digest": "digest"}
                        ],
                        "fr": [],
                    }
                def register_translations(self, *args):
                    return True

            def translated_with_usage(*args, **kwargs):
                add_usage("google_chars", 42)
                return {"title": ("Bonjour", "digest")}

            engine.ShopifyClient = FakeClient
            engine.translate_product_fields = translated_with_usage
            job = engine.TranslationJob("job-usage", {
                "store_domain": "demo.myshopify.com",
                "store_token": "secret",
                "locales": ["fr"],
                "resource_types": ["PRODUCT"],
            })
            job._execute()

            usage = db.get_job("job-usage")["usage"]
            assert usage["google_chars"] == 42
            assert usage["deepl_chars"] == 0
            assert job.summary["usage"]["google_chars"] == 42
            assert get_all_usage()["google_chars"] == 42
            """
        )

    def test_failure_reasons_are_persisted_for_translation_and_shopify_errors(self):
        self.run_script(
            f"""
            import asyncio
            import sys
            sys._MEIPASS = {str(ROOT)!r}
            import app
            import engine
            from database import db

            class FakeClient:
                def __init__(self, domain, token, api_version):
                    self.domain = domain
                    self.last_error = None
                def get_shop_locales(self):
                    return "en", {{"fr": "French"}}
                def iter_translatable_resources(self, resource_type, locales):
                    yield {{
                        "resourceId": "gid://shopify/Product/failure",
                        "handle": "demo",
                        "translatableContent": [
                            {{"key": "title", "value": "Title", "digest": "digest"}}
                        ],
                        "fr": [],
                    }}
                def register_translations(self, resource_id, locale, translations):
                    self.last_error = "translations.0.translatableContentDigest: digest is stale"
                    return False

            def fail_translation(*args, **kwargs):
                raise engine.TranslationUnavailableError(
                    "[fr] 所有翻译引擎均失败。Google Translate: timeout; MyMemory: quota",
                    attempts=[
                        {{"engine": "Google Translate", "error": "timeout"}},
                        {{"engine": "MyMemory", "error": "quota"}},
                    ],
                    field="title",
                )

            engine.ShopifyClient = FakeClient
            engine.translate_product_fields = fail_translation
            translation_job = engine.TranslationJob("job-translate-fail", {{
                "store_domain": "demo.myshopify.com",
                "store_token": "secret",
                "locales": ["fr"],
                "resource_types": ["PRODUCT"],
            }})
            events = []
            translation_job._execute(events.append)
            summary = db.get_job("job-translate-fail")["summary"]
            assert summary["total_failed"] == 1
            assert summary["failure_reasons"]["翻译引擎不可用"] == 1
            product_done = next(event for event in events if event["type"] == "product_done")
            detail = product_done["failure_details"][0]
            assert detail["field"] == "title"
            assert detail["attempts"][0]["engine"] == "Google Translate"

            engine.translate_product_fields = lambda *args, **kwargs: {{
                "title": ("Bonjour", "digest")
            }}
            write_job = engine.TranslationJob("job-write-fail", {{
                "store_domain": "demo.myshopify.com",
                "store_token": "secret",
                "locales": ["fr"],
                "resource_types": ["PRODUCT"],
            }})
            write_job._execute()
            write_summary = db.get_job("job-write-fail")["summary"]
            assert write_summary["failure_reasons"]["内容摘要过期"] == 1

            report = asyncio.run(app.download_job_report("job-translate-fail", True)).body.decode("utf-8-sig")
            assert "失败原因汇总,翻译引擎不可用: 1" in report
            assert "Google Translate: timeout" in report
            """
        )

    def test_openai_seo_rewrite_uses_glossary_and_tracks_usage(self):
        self.run_script(
            """
            import sys
            import types
            from types import SimpleNamespace

            import seo_glossary
            import seo_optimizer
            from utils.stats_tracker import get_all_usage

            seo_glossary.save_term({
                "term": "wireless charger",
                "locale": "en",
                "resource_type": "PRODUCT",
                "term_type": "core",
            })
            seo_glossary.save_term({
                "term": "DemoBrand",
                "locale": "ALL",
                "resource_type": "PRODUCT",
                "term_type": "brand",
            })
            seo_glossary.save_term({
                "term": "cheap",
                "locale": "en",
                "resource_type": "PRODUCT",
                "term_type": "forbidden",
            })

            captured = {}

            class FakeResponses:
                def create(self, **kwargs):
                    captured["model"] = kwargs["model"]
                    captured["prompt"] = kwargs["input"][1]["content"]
                    return SimpleNamespace(output_text="DemoBrand wireless charger")

            class FakeOpenAI:
                def __init__(self, api_key):
                    captured["api_key"] = api_key
                    self.responses = FakeResponses()

            fake_openai = types.ModuleType("openai")
            fake_openai.OpenAI = FakeOpenAI
            sys.modules["openai"] = fake_openai

            seo_optimizer.settings.OPENAI_API_KEY = "sk-test"
            seo_optimizer.settings.OPENAI_MODEL = "gpt-test"
            seo_optimizer.settings.SEO_AI_PROVIDER = "openai"
            seo_optimizer.settings.GEMINI_API_KEY = ""
            seo_optimizer.settings.GROQ_API_KEY = ""

            rewritten, metadata = seo_optimizer.seo_rewrite_product(
                {"title": ("Phone charger", "digest")},
                "en",
                resource_type="PRODUCT",
                return_metadata=True,
            )

            assert rewritten["title"][0] == "DemoBrand wireless charger"
            assert captured["model"] == "gpt-test"
            assert "wireless charger" in captured["prompt"]
            assert "禁用词: cheap" in captured["prompt"]
            used = {term["term"] for term in metadata["used_terms"]}
            assert used == {"wireless charger", "DemoBrand"}
            assert get_all_usage()["openai_requests"] == 1
            """
        )


class CliBehaviorTests(IsolatedProcessTestCase):
    def test_cli_defaults_to_translation_only_and_skips_current_translations(self):
        self.run_script(
            """
            import sys
            import main

            sys.argv = ["main.py"]
            args = main.parse_args()
            assert args.seo is False

            class Client:
                domain = "demo.myshopify.com"
                def register_translations(self, *args):
                    raise AssertionError("current translation should not be registered")

            main.translate_product_fields = lambda *args, **kwargs: (
                (_ for _ in ()).throw(AssertionError("current translation should not be translated"))
            )
            stats = main.process_resource(
                {
                    "resourceId": "gid://shopify/Product/1",
                    "translatableContent": [
                        {"key": "title", "value": "Title", "digest": "digest"}
                    ],
                    "fr": [{"key": "title", "outdated": False}],
                },
                Client(),
                ["fr"],
                False,
                set(),
                False,
            )
            assert stats["locales_skipped"] == ["fr"]
            assert stats["locales_success"] == []
            """
        )


class DeliveryWorkflowTests(IsolatedProcessTestCase):
    def test_startup_marks_abandoned_jobs_as_interrupted(self):
        self.run_script(
            f"""
            import sys
            sys._MEIPASS = {str(ROOT)!r}
            from database import db

            db.create_job("abandoned", "demo.myshopify.com", {{
                "store_domain": "demo.myshopify.com",
                "locales": ["fr"],
            }})
            db.update_job_status("abandoned", "running")

            import app
            assert app.recover_interrupted_jobs() == 1

            recovered = db.get_job("abandoned")
            assert recovered["status"] == "interrupted"
            assert "续跑" in recovered["error"]
            """
        )

    def test_report_is_safe_and_interrupted_job_can_be_resumed(self):
        self.run_script(
            f"""
            import asyncio
            import sys
            sys._MEIPASS = {str(ROOT)!r}
            import app

            app.db.create_job("report-one", "demo.myshopify.com", {{
                "store_domain": "demo.myshopify.com",
                "store_token": "shpat_must_not_export",
                "locales": ["fr"],
                "resource_types": ["PRODUCT"],
                "dry_run": False,
            }})
            app.db.add_log("report-one", "log", "=spreadsheet()", {{
                "resource_type": "PRODUCT",
                "product_id": "=1+1",
                "locale": "fr",
            }})
            app.db.update_job_status("report-one", "error", summary={{
                "products_processed": 1,
                "total_success": 0,
                "total_failed": 1,
                "total_skipped": 0,
            }}, error="provider unavailable")
            app.db.add_job_usage("report-one", "google_chars", 42)
            response = asyncio.run(app.download_job_report("report-one", True))
            report = response.body.decode("utf-8-sig")
            assert "shpat_must_not_export" not in report
            assert "'=spreadsheet()" in report
            assert "'=1+1" in report
            assert "Google 翻译字符数,42" in report

            class DummyJob:
                def __init__(self, job_id, config):
                    self.job_id = job_id
                    self.config = config
                    self.status = "pending"
                    self.logs = []
                    self.summary = {{}}
                def run(self, callback=None):
                    self.status = "running"

            app.TranslationJob = DummyJob
            app.store_manager.get_store = lambda domain: {{
                "domain": "demo.myshopify.com",
                "token": "in-memory-token",
                "api_version": "2026-04",
            }}
            result = asyncio.run(app.retry_job("report-one", True))
            resumed = app.jobs[result["job_id"]]
            assert resumed.config["store_token"] == "in-memory-token"
            assert resumed.config["locales"] == ["fr"]
            assert result["status"] == "started"
            """
        )

    def test_analysis_and_export_variants_are_structured(self):
        self.run_script(
            f"""
            import asyncio
            import sys
            sys._MEIPASS = {str(ROOT)!r}
            import app

            failure = {{
                "stage": "translation",
                "stage_label": "翻译引擎",
                "category": "翻译引擎不可用",
                "reason": "Google Translate: timeout",
                "advice": "稍后重试",
                "resource_type": "PRODUCT",
                "product_id": "123",
                "handle": "blue-shirt",
                "locale": "de",
                "field": "title",
                "attempts": [{{"engine": "Google Translate", "error": "timeout"}}],
            }}

            app.db.create_job("visual-one", "demo.myshopify.com", {{
                "store_domain": "demo.myshopify.com",
                "locales": ["fr", "de"],
                "resource_types": ["PRODUCT"],
                "dry_run": False,
            }})
            app.db.add_log("visual-one", "log", "de failed", {{
                "resource_type": "PRODUCT",
                "product_id": "123",
                "locale": "de",
                "failure": failure,
            }})
            app.db.add_log("visual-one", "product_done", "done", {{
                "resource_type": "PRODUCT",
                "product_id": "123",
                "handle": "blue-shirt",
                "domain": "demo.myshopify.com",
                "dry_run": False,
                "success": ["fr"],
                "failed": ["de"],
                "skipped": ["it"],
                "interrupted": [],
                "failure_details": [failure],
            }})
            app.db.add_log("visual-one", "log", "SEO term used", {{
                "resource_type": "PRODUCT",
                "product_id": "123",
                "locale": "fr",
                "seo_terms_used": [{{"term": "wireless charger", "term_type": "core"}}],
            }})
            app.db.update_job_status("visual-one", "done", summary={{
                "products_processed": 1,
                "total_success": 1,
                "total_failed": 1,
                "total_skipped": 1,
                "resources_interrupted": 0,
                "failure_reasons": {{"翻译引擎不可用": 1}},
                "seo_terms_used": {{"wireless charger": 1}},
            }})
            app.db.add_job_usage("visual-one", "google_chars", 120)
            app.db.add_job_usage("visual-one", "deepl_chars", 30)
            app.db.add_job_usage("visual-one", "mymemory_words", 5)
            app.db.add_job_usage("visual-one", "gemini_requests", 2)
            app.db.add_job_usage("visual-one", "openai_requests", 1)

            analysis = asyncio.run(app.get_job_analysis("visual-one", True))
            assert analysis["totals"]["translation_chars"] == 150
            assert analysis["totals"]["ai_requests"] == 3
            assert analysis["status_counts"]["success"] == 1
            assert analysis["status_counts"]["failed"] == 1
            assert analysis["status_counts"]["skipped"] == 1
            assert len(analysis["failure_details"]) == 1
            assert analysis["seo_terms_used"]["wireless charger"] == 2
            assert analysis["locale_breakdown"][0]["locale"] == "de"

            full = asyncio.run(app.download_job_report("visual-one", True)).body.decode("utf-8-sig")
            assert "语言维度汇总" in full
            assert "成功/失败/跳过明细" in full
            assert "https://demo.myshopify.com/fr/products/blue-shirt" in full
            assert "OpenAI SEO 请求数,1" in full
            assert "本次使用 SEO 词,wireless charger: 2" in full

            failures = asyncio.run(app.download_failure_report("visual-one", True)).body.decode("utf-8-sig")
            assert "失败清单" in failures
            assert "翻译引擎不可用" in failures
            assert "Google Translate: timeout" in failures

            delivery = asyncio.run(app.download_delivery_report("visual-one", True)).body.decode("utf-8-sig")
            assert "客户交付报告" in delivery
            assert "已交付" in delivery
            assert "未交付，需复核后续跑" in delivery
            assert "使用 SEO 词,wireless charger: 2" in delivery
            assert "Google Translate: timeout" not in delivery
            """
        )

    def test_new_tasks_initialize_usage_without_backfilling_legacy_jobs(self):
        self.run_script(
            """
            import json
            import sqlite3
            from database import db

            db.create_job("new-task", "demo.myshopify.com", {
                "store_domain": "demo.myshopify.com",
                "locales": ["fr"],
            })
            new_usage = db.get_job("new-task")["usage"]
            assert new_usage["google_chars"] == 0
            assert new_usage["deepl_chars"] == 0

            with sqlite3.connect(db.db_path) as conn:
                conn.execute(
                    "INSERT INTO jobs (job_id, store_domain, config, status) VALUES (?, ?, ?, ?)",
                    ("legacy-task", "demo.myshopify.com", json.dumps({}), "done"),
                )
                conn.commit()
            assert db.get_job("legacy-task")["usage"] is None
            """
        )

    def test_buffered_log_timestamps_and_old_stopped_summary_are_repaired(self):
        self.run_script(
            """
            from database import db

            db.create_job("old-stopped", "demo.myshopify.com", {
                "store_domain": "demo.myshopify.com",
                "locales": ["fr"],
            })
            db.add_log(
                "old-stopped",
                "product_start",
                "started",
                {"product_id": "1"},
                created_at="2026-05-25 08:00:01",
            )
            db.add_log(
                "old-stopped",
                "product_done",
                "unfinished",
                {"success": [], "failed": [], "skipped": []},
                created_at="2026-05-25 08:01:02",
            )
            db.flush()
            db.update_job_status("old-stopped", "stopped", summary={
                "products_processed": 1,
                "total_success": 0,
                "total_failed": 0,
                "total_skipped": 0,
            })

            logs = db.get_job_logs("old-stopped")
            assert [entry["created_at"] for entry in logs] == [
                "2026-05-25 08:00:01",
                "2026-05-25 08:01:02",
            ]
            assert db.backfill_stopped_job_summaries() == 1
            assert db.get_job("old-stopped")["summary"]["resources_interrupted"] == 1
            """
        )


if __name__ == "__main__":
    unittest.main()
