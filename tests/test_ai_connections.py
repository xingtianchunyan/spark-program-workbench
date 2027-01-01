"""Local HTTP tests with four disposable wallet sessions, real public Talk excerpts and no model traffic."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from zipfile import ZipFile

import test_personal_ai as existing
from spark_web import ai_providers, ai_transport, backups, config, legacy, personal_ai, server


CHECK = "/api/ai/test-connection"
CUSTOM = dict(provider="custom", model="custom-text", base_url="https://team.example.com/v1",
              api_key="fixture-team-key")


def seedsong():
    """Use the public Dec 24 Seedsong reply, or its checked-in opening excerpt in CI."""
    filename = os.environ.get("SPARK_SEEDSONG_TOPIC")
    excerpt = "已修复，请检查"
    if not filename:
        return excerpt
    topic = json.loads(Path(filename).read_text(encoding="utf-8"))
    post = next(p for p in topic["post_stream"]["posts"] if p["post_number"] == 21)
    if topic["id"] != 10997 or post["id"] != 28690 or excerpt not in post["cooked"]:
        raise ValueError("Expected the public Seedsong post #21")
    return post["cooked"]


class AIConnections(existing.PersonalFixture):
    def test_every_preset_preserves_manual_model_and_independent_shared_key(self):
        catalog = ai_providers.catalog()
        names = {row["id"]: ai_providers.key_name(row["id"]) for row in catalog}
        self.assertEqual(len(set(names.values())), len(catalog))
        self.assertEqual(names["kimi"], "SPARK_KIMI_API_KEY")
        self.assertEqual(names["siliconflow"], "SPARK_AI_API_KEY")
        for row in catalog:
            provider = row["id"]
            with self.subTest(provider=provider):
                values = dict(provider=provider, model="team/model-v1.2", api_key="fixture-" + provider)
                if row["custom"]:
                    values["base_url"] = CUSTOM["base_url"]
                    self.assertEqual(self.save(dict(values, model=""))[0], 400)
                    self.assertEqual(self.app.call(dict(values, model="", enabled=True), path=existing.PERSONAL)[0], 400)
                else:
                    self.assertEqual(self.save(dict(values, base_url=CUSTOM["base_url"]))[0], 400)
                self.assertEqual(self.save(values)[0], 200)
                actual, key, model = legacy.shared_ai_credentials()
                self.assertEqual((actual, key, model), (provider, values["api_key"], values["model"]))
                private = dict(values, enabled=True, api_key="private-key-" + provider)
                self.assertEqual(self.app.call(private, path=existing.PERSONAL)[0], 200)
                with personal_ai.request_scope(self.root, "hanssen"):
                    self.assertEqual(legacy.ai_credentials(), (actual, private["api_key"], model))
        env = config.load_env(self.env)
        for provider, name in names.items():
            self.assertEqual(env[name], "fixture-" + provider)

    def test_four_private_routes_on_one_protocol_and_background_share_no_credentials(self):
        self.assertEqual(self.save(CUSTOM)[0], 200)
        with self.app.store.transaction() as db:
            db.execute("UPDATE users SET role='operator'")
        accounts = server.WALLET_BINDINGS
        self.assertEqual(set(accounts.values()), {"hanssen", "zz_tovarishch", "xingtianchunyan", "yixiu.ckbfans.bit"})
        profiles = {role: dict(CUSTOM, enabled=True, api_key="fixture-private-" + role,
                               base_url=f"https://{role}.example.com/v1", model="text-" + role)
                    for role in accounts}
        for role, profile in profiles.items():
            self.assertEqual(self.app.call(profile, path=existing.PERSONAL, role=role)[0], 200)
        for role, profile in profiles.items():
            state = self.state(role)
            self.assertEqual(state["can_vote"], accounts[role] != "xingtianchunyan")
            self.assertEqual(state["ai"]["base_url"], CUSTOM["base_url"])
            self.assertEqual(state["personal_ai"]["base_url"], profile["base_url"])
            self.assertEqual(state["effective_ai"]["scope"], "personal")
            self.assertEqual(state["ai_providers"], ai_providers.catalog())
            self.assertNotIn("fixture-private-", json.dumps(state))
            for other in profiles:
                if other != role:
                    self.assertNotIn(profiles[other]["base_url"], json.dumps(state))
        status, state = self.app.call(path="/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["ai_providers"], ai_providers.catalog())
        barrier = Barrier(4, timeout=4)
        post = seedsong()

        def translate(operation, provider, key, prompt, model, **options):
            barrier.wait()
            role = prompt.rsplit("\n", 1)[1]
            expected = profiles[role]
            self.assertIn(post, prompt)
            self.assertEqual((provider, key, key.base_url, model),
                             ("custom", expected["api_key"], expected["base_url"], expected["model"]))
            return role, None

        with patch.object(server, "_call_ai", side_effect=translate), ThreadPoolExecutor(4) as pool:
            calls = {role: pool.submit(self.app.call, {"text": post + "\n" + role},
                                       path=existing.TRANSLATE, role=role) for role in accounts}
            for role, task in calls.items():
                self.assertEqual(task.result(), (200, {"content": role}))
        provider, key, model = legacy.ai_credentials()
        self.assertEqual((provider, key, key.base_url, model),
                         ("custom", CUSTOM["api_key"], CUSTOM["base_url"], CUSTOM["model"]))

    def test_custom_url_and_protocol_changes_require_key_and_failed_save_restores_pair(self):
        personal = dict(CUSTOM, enabled=True, api_key="fixture-my-key")
        self.assertEqual(self.save(CUSTOM)[0], 200)
        self.assertEqual(self.app.call(personal, path=existing.PERSONAL)[0], 200)
        before = self.snapshot()
        for changes in ({"base_url": "https://new.example.com/v1"}, {"provider": "custom_responses"},
                        {"provider": "custom_messages"}, {"provider": "kimi"}, {"base_url": ""},
                        {"base_url": "http://example.com"}, {"headers": {"Authorization": "bad"}}):
            with self.subTest(changes=changes):
                self.assertEqual(self.save(dict(CUSTOM, **changes, api_key=""))[0], 400)
                other = dict(personal, **changes, api_key="")
                self.assertEqual(self.app.call(other, path=existing.PERSONAL)[0], 400)
                self.assertEqual(before, self.snapshot())
        modified = dict(CUSTOM, base_url="https://new.example.com/v1", api_key="fixture-changed")
        with patch.object(legacy, "save_ai_preferences", side_effect=OSError(modified["api_key"])):
            status, response = self.save(modified)
            self.assertEqual(status, 500)
            self.assertNotIn(modified["api_key"], json.dumps(response))
        self.assertEqual(before, self.snapshot())
        for provider in ("custom", "custom_messages", "custom_responses"):
            modified["provider"] = provider
            self.assertEqual(self.save(modified)[0], 200)
            self.assertEqual(self.save(dict(modified, api_key="", model="edited"))[0], 200)
            self.assertEqual(self.app.call(dict(modified, enabled=True), path=existing.PERSONAL)[0], 200)
            self.assertEqual(self.app.call(dict(modified, enabled=False, api_key=""), path=existing.PERSONAL)[0], 200)
        self.assertEqual(self.save(dict(provider="kimi", model="initial", api_key=""))[0], 200)
        self.assertEqual(legacy.ai_credentials(), ("kimi", "fixture-old-key", "initial"))
        self.assertEqual(self.save(dict(modified, api_key=""))[0], 400)

    def test_probe_rejects_unsaved_disabled_and_unprivileged_requests_and_never_falls_back(self):
        saved = dict(CUSTOM, enabled=True, api_key="fixture-private")
        with patch.object(ai_transport, "generate") as probe:
            for role in ("viewer", "guest", None):
                self.assertEqual(self.app.call({"scope": "shared"}, path=CHECK, role=role)[0], 403)
            self.assertEqual(self.app.call({"scope": "shared"}, path=CHECK, csrf=False)[0], 403)
            for body in ({}, {"scope": "active"}, {"scope": "personal"},
                         {"scope": "shared", "api_key": "fixture-new-key"}, {"scope": "shared", "prompt": "x"},
                         {"scope": "shared", "base_url": CUSTOM["base_url"]}, {"scope": "personal", "member": "zz"}):
                self.assertEqual(self.app.call(body, path=CHECK)[0], 400)
            self.assertEqual(self.app.call(dict(saved, enabled=False), path=existing.PERSONAL)[0], 200)
            self.assertEqual(self.app.call({"scope": "personal"}, path=CHECK)[0], 400)
            probe.assert_not_called()
            self.assertEqual(self.app.call(saved, path=existing.PERSONAL)[0], 200)
            probe.return_value = (None, "连接超时")
            self.assertEqual(self.app.call({"scope": "personal"}, path=CHECK), (400, {"error": "连接超时"}))
            probe.assert_called_once_with("custom", saved["api_key"], "Reply with just OK.", saved["model"],
                                          timeout=25, probe_scope="personal")
            self.assertEqual(probe.call_args.args[1].base_url, saved["base_url"])
            probe.reset_mock()
            probe.return_value = ("fixture-not-for-display", None)
            status, response = self.app.call({"scope": "shared"}, path=CHECK)
            self.assertEqual(status, 200)
            self.assertGreaterEqual(response.pop("elapsed_ms"), 0)
            self.assertEqual(response, dict(ok=True, scope="shared", provider="kimi", model="initial"))
            probe.assert_called_once_with("kimi", "fixture-old-key", "Reply with just OK.", "initial",
                                          timeout=25, probe_scope="shared")
        self.assertEqual(self.app.store.query("SELECT * FROM review_drafts"), [])

    def test_shared_endpoint_is_private_to_editors_and_nonportable(self):
        self.assertEqual(self.save(CUSTOM)[0], 200)
        for target in (self.state("viewer"), self.app.store.audit_events(), json.loads(self.data.read_text())):
            self.assertNotIn(CUSTOM["base_url"], json.dumps(target))
            self.assertNotIn(CUSTOM["api_key"], json.dumps(target))
        self.assertNotIn(CUSTOM["api_key"], json.dumps(self.state("operator")))
        with backups.snapshot(self.app.store, self.root, self.root / "knowledge") as archive, ZipFile(archive) as z:
            for path in z.namelist():
                self.assertNotIn(CUSTOM["base_url"].encode(), z.read(path))
                self.assertNotIn(CUSTOM["api_key"].encode(), z.read(path))

    def test_shared_request_freezes_route_and_never_joins_split_environment_values(self):
        self.assertEqual(self.save(CUSTOM)[0], 200)
        changed = dict(CUSTOM, base_url="https://new.example.com/v1", api_key="fixture-changed", model="new")
        with legacy.shared_ai_scope():
            before = legacy.ai_settings()
            self.assertEqual(self.save(changed)[0], 200)
            provider, key, model = legacy.shared_ai_credentials(before["provider"])
            self.assertEqual((provider, key, key.base_url, model),
                             ("custom", CUSTOM["api_key"], CUSTOM["base_url"], CUSTOM["model"]))
        self.assertEqual(legacy.ai_settings()["base_url"], changed["base_url"])
        name = ai_providers.key_name("custom")
        url_name = name.removesuffix("_API_KEY") + "_BASE_URL"
        self.assertIn(url_name, config.load_env(self.env))
        self.env.write_text(f'{name}="fixture-env-key"\n')
        with patch.dict(os.environ, {url_name: "https://elsewhere.example.com/v1"}), patch.object(ai_transport, "generate") as probe:
            self.assertFalse(self.state("operator")["ai"]["has_key"])
            self.assertEqual(self.app.call({"scope": "shared"}, path=CHECK)[0], 400)
            probe.assert_not_called()

    def test_old_encrypted_profile_and_shared_draft_provider_guard(self):
        folder = self.root / ".personal-ai"
        folder.mkdir(mode=0o700)
        cipher = personal_ai._cipher(folder, create=True)
        data = dict(member="hanssen", provider="kimi", enabled=True, api_key="old-key", model="custom-id")
        (folder / "hanssen.bin").write_bytes(cipher.encrypt(json.dumps(data).encode()))
        with personal_ai.request_scope(self.root, "hanssen"):
            self.assertEqual(legacy.ai_credentials(), ("kimi", "old-key", "custom-id"))
        self.assertEqual(self.save(CUSTOM)[0], 200)
        # Provider checks apply only once we know this is a model-backed reply.
        topic = dict(id=10997, title="Seedsong", tags=["In-Progress"])
        post = dict(title="Seedsong", content=seedsong(), author="Officeyutong")
        with patch.object(legacy, "fetch_topic", return_value=topic), \
             patch.object(legacy, "parse_post_from_topic", return_value=post), \
             self.assertRaisesRegex(ValueError, "共用 AI 服务商已更改"):
            legacy.ai_draft_plan(dict(provider="kimi", model="another-id", standalone=True,
                                      topic_id="10997", template="周报互动-轻柔提醒", knowledge_mode="off"))
