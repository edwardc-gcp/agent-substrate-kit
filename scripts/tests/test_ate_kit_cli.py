#!/usr/bin/env python3
"""Offline unit tests for the unified `ate-kit` CLI (`src/ate_kit/`)."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from ate_kit import cli  # noqa: E402
from ate_kit.runner import CmdResult  # noqa: E402


V1_TEMPLATE = """metadata:
  name: triage-bot-v1
  atespace: triage-lab
containers:
- name: agent
  image: us-central1-docker.pkg.dev/demo/repo/triage-bot@sha256:1111111111111111111111111111111111111111111111111111111111111111
  wakeupProbe:
    httpGet:
      path: /readyz
      port: 80
  volumeMounts:
  - name: workspace
    mountPath: /workspace
volumes:
- name: workspace
  durableDir: {}
"""

V2_TEMPLATE_OK = """metadata:
  name: triage-bot-v2
  atespace: triage-lab
containers:
- name: agent
  image: us-central1-docker.pkg.dev/demo/repo/triage-bot@sha256:2222222222222222222222222222222222222222222222222222222222222222
  wakeupProbe:
    httpGet:
      path: /readyz
      port: 80
  volumeMounts:
  - name: workspace
    mountPath: /workspace
volumes:
- name: workspace
  durableDir: {}
"""

V2_TEMPLATE_BAD_VOL = """metadata:
  name: triage-bot-v2
  atespace: triage-lab
containers:
- name: agent
  image: us-central1-docker.pkg.dev/demo/repo/triage-bot@sha256:2222222222222222222222222222222222222222222222222222222222222222
  wakeupProbe:
    httpGet:
      path: /readyz
      port: 80
  volumeMounts:
  - name: workspace
    mountPath: /data
volumes:
- name: workspace
  durableDir: {}
"""


def run_cli(argv, extra_env=None):
  out = io.StringIO()
  err = io.StringIO()
  ctx = mock.patch.dict(os.environ, extra_env, clear=False) if extra_env else mock.patch.dict(os.environ, {}, clear=False)
  with ctx, mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
    rc = cli.main(argv)
  return rc, out.getvalue(), err.getvalue()


class ZeroInstallLauncherTests(unittest.TestCase):
  def test_scripts_ate_kit_runs_without_pip_or_uv_install(self):
    launcher = ROOT / "scripts" / "ate-kit"
    self.assertTrue(launcher.is_file())
    self.assertTrue(os.access(launcher, os.X_OK), "scripts/ate-kit must be executable")
    res = subprocess.run(
        [str(launcher), "--version"],
        capture_output=True, text=True, check=False,
    )
    self.assertEqual(res.returncode, 0, msg=res.stderr)
    self.assertIn("ate-kit 0.4.1", res.stdout)
    res_docs = subprocess.run(
        [str(launcher), "docs"],
        capture_output=True, text=True, check=False,
    )
    self.assertEqual(res_docs.returncode, 0, msg=res_docs.stderr)
    self.assertIn("https://ate.dev/llms.txt", res_docs.stdout)


class SetupCommandTests(unittest.TestCase):
  def test_setup_dry_run_and_install_prints_workflow_path_last_line(self):
    with tempfile.TemporaryDirectory() as tmp:
      fake_home = Path(tmp) / "home"
      (fake_home / ".claude").mkdir(parents=True)
      (fake_home / ".codex").mkdir(parents=True)

      rc, out, err = run_cli(["setup", "--dry-run", "--home", str(fake_home)])
      self.assertEqual(rc, 0, msg=err)
      last = out.strip().splitlines()[-1]
      self.assertTrue(last.endswith("substrate-workflow/SKILL.md"), msg=last)
      self.assertFalse(Path(last).exists(), "dry-run must not write files")

      rc, out, err = run_cli(["setup", "--home", str(fake_home)])
      self.assertEqual(rc, 0, msg=err)
      last = out.strip().splitlines()[-1]
      wf_path = Path(last)
      self.assertTrue(wf_path.is_file(), msg=f"missing {wf_path}")
      wf_text = wf_path.read_text(encoding="utf-8")
      # Installed copy rewrites ../../references/ -> references/ and copies references/
      self.assertIn("references/agent_contracts.md", wf_text)
      self.assertNotIn("../../references/", wf_text)
      self.assertTrue((wf_path.parent / "references" / "agent_contracts.md").is_file())
      # Also installed into detected Claude Code & Codex roots
      self.assertTrue((fake_home / ".claude" / "skills" / "substrate-ops" / "SKILL.md").is_file())
      self.assertTrue((fake_home / ".claude" / "skills" / "substrate-perf" / "SKILL.md").is_file())
      self.assertTrue((fake_home / ".codex" / "skills" / "substrate-adopt" / "SKILL.md").is_file())
      self.assertTrue((fake_home / ".codex" / "skills" / "substrate-perf" / "SKILL.md").is_file())


class ValidateCompareVolumesTests(unittest.TestCase):
  def test_compare_volumes_pass_and_fail(self):
    with tempfile.TemporaryDirectory() as tmp:
      v1 = Path(tmp) / "v1.yaml"
      v2_ok = Path(tmp) / "v2-ok.yaml"
      v2_bad = Path(tmp) / "v2-bad.yaml"
      v1.write_text(V1_TEMPLATE, encoding="utf-8")
      v2_ok.write_text(V2_TEMPLATE_OK, encoding="utf-8")
      v2_bad.write_text(V2_TEMPLATE_BAD_VOL, encoding="utf-8")

      rc, out, _ = run_cli(["validate", str(v2_ok), "--compare-volumes", str(v1)])
      self.assertEqual(rc, 0, msg=out)
      self.assertIn("[PASS] Volumes and volumeMounts match", out)

      rc, out, _ = run_cli(["validate", str(v2_bad), "--compare-volumes", str(v1)])
      self.assertEqual(rc, 1, msg=out)
      self.assertIn("Volume/volumeMount mismatch", out)


class UpgradeCommandTests(unittest.TestCase):
  def test_upgrade_suspends_and_tags_before_creating_v2_template(self):
    calls = []
    v2_created = {"done": False}

    def fake_run(cmd, **kwargs):
      del kwargs
      calls.append(cmd)
      joined = " ".join(cmd)
      if "get actor dev-alice" in joined:
        state = "ACTOR_STATE_RUNNING" if len(calls) <= 4 else "ACTOR_STATE_RUNNING"
        return CmdResult(0, json.dumps({
            "actorTemplate": {"name": "triage-bot-v1"},
            "status": {
                "state": state,
                "workerAssignment": {"workerPod": "warm-gvisor-triage-abc"},
            },
        }), "")
      if "get actor-template triage-bot-v1" in joined:
        return CmdResult(0, json.dumps({
            "volumes": [{"name": "workspace", "durableDir": {}}],
            "containers": [{"name": "agent", "volumeMounts": [{"name": "workspace", "mountPath": "/workspace"}]}],
        }), "")
      if "get actor-template triage-bot-v2" in joined:
        if not v2_created["done"]:
          return CmdResult(1, "", "NotFound")
        return CmdResult(0, json.dumps({
            "status": {"goldenSnapshotStatus": {"goldenTag": {"name": "golden-v2-uuid"}}}
        }), "")
      if "create actor-template" in joined:
        v2_created["done"] = True
        return CmdResult(0, "created", "")
      if "resume actor dev-alice" in joined:
        return CmdResult(0, "Tracing enabled. Trace ID: deadbeef1234\n", "")
      return CmdResult(0, "ok", "")

    with tempfile.TemporaryDirectory() as tmp:
      v2 = Path(tmp) / "v2.yaml"
      v2.write_text(V2_TEMPLATE_OK, encoding="utf-8")
      with mock.patch("ate_kit.upgrade_cmd.run_cmd", side_effect=fake_run):
        rc, out, err = run_cli([
            "upgrade", "dev-alice", "-a", "triage-lab",
            "--to-template", "triage-bot-v2",
            "--template-file", str(v2),
            "--tag", "pre-v2-upgrade",
            "--json",
        ])
      self.assertEqual(rc, 0, msg=err)
      data = json.loads(out)
      self.assertEqual(data["rollback_tag"], "pre-v2-upgrade")
      self.assertEqual(data["golden_tag"], "golden-v2-uuid")
      self.assertEqual(data["trace_id"], "deadbeef1234")

      # Crucial invariant: suspend & create tag MUST happen BEFORE create actor-template!
      joined_calls = [" ".join(c) for c in calls]
      idx_suspend = next(i for i, c in enumerate(joined_calls) if "suspend actor dev-alice" in c)
      idx_tag = next(i for i, c in enumerate(joined_calls) if "create tag pre-v2-upgrade" in c)
      idx_create_v2 = next(i for i, c in enumerate(joined_calls) if "create actor-template" in c)
      idx_update = next(i for i, c in enumerate(joined_calls) if "update actor dev-alice" in c)
      self.assertLess(idx_suspend, idx_tag)
      self.assertLess(idx_tag, idx_create_v2)
      self.assertLess(idx_create_v2, idx_update)

  def test_upgrade_rejects_crashed_actor(self):
    def fake_run(cmd, **kwargs):
      del cmd, kwargs
      return CmdResult(0, json.dumps({
          "actorTemplate": {"name": "triage-bot-v1"},
          "status": {"state": "ACTOR_STATE_CRASHED"},
      }), "")

    with mock.patch("ate_kit.upgrade_cmd.run_cmd", side_effect=fake_run):
      rc, _, err = run_cli(["upgrade", "dev-carol", "-a", "triage-lab", "--to-template", "triage-bot-v2"])
    self.assertEqual(rc, 1)
    self.assertIn("ACTOR_STATE_CRASHED", err)


class EgressCommandTests(unittest.TestCase):
  def test_egress_allow_handles_exit0_empty_policy_then_updates_preserving_uid(self):
    sent = []

    def fake_run_empty(cmd, input_text=None, **kwargs):
      del kwargs
      sent.append((cmd, input_text))
      if "get" in cmd:
        # Upstream v1.1.0 quirk: exits 0 with human message when actor has no policy!
        return CmdResult(0, 'actor "dev-alice" in atespace "triage-lab" has no egress policy\n', "")
      return CmdResult(0, "created", "")

    with mock.patch("ate_kit.egress_cmd.run_cmd", side_effect=fake_run_empty):
      rc, out, err = run_cli([
          "egress", "allow", "dev-alice", "-a", "triage-lab",
          "--host", "aiplatform.googleapis.com",
          "--replace-header", "Authorization:Bearer :ate-secret://k8s.io/default/agent-secrets/vertex-creds/token",
          "--json",
      ])
    self.assertEqual(rc, 0, msg=err)
    self.assertEqual(json.loads(out)["action"], "create")
    self.assertIn("create", sent[1][0])
    created_doc = json.loads(sent[1][1])
    self.assertEqual(
        created_doc["rules"][0]["https"]["effects"]["replaceHeaders"][0]["credentialUri"],
        "ate-secret://k8s.io/default/agent-secrets/vertex-creds/token",
    )

    # Now update existing policy: must preserve metadata.uid & metadata.version
    sent.clear()
    existing_doc = {
        "metadata": {"name": "default", "uid": "uid-123", "version": "1"},
        "rules": [{"https": {"hostnames": ["aiplatform.googleapis.com"], "ports": {"numbers": [443]}}}],
    }

    def fake_run_update(cmd, input_text=None, **kwargs):
      del kwargs
      sent.append((cmd, input_text))
      if "get" in cmd:
        return CmdResult(0, json.dumps(existing_doc), "")
      return CmdResult(0, "updated", "")

    with mock.patch("ate_kit.egress_cmd.run_cmd", side_effect=fake_run_update):
      rc, out, err = run_cli([
          "egress", "allow", "dev-alice", "-a", "triage-lab",
          "--host", "api.github.com", "--json",
      ])
    self.assertEqual(rc, 0, msg=err)
    self.assertEqual(json.loads(out)["action"], "update")
    updated_doc = json.loads(sent[1][1])
    self.assertEqual(updated_doc["metadata"]["uid"], "uid-123")
    self.assertEqual(updated_doc["metadata"]["version"], "1")
    self.assertEqual(len(updated_doc["rules"]), 2)


class AccessCommandTests(unittest.TestCase):
  def test_access_bind_creates_sa_policy_and_scoped_token(self):
    calls = []

    def fake_run(cmd, input_text=None, **kwargs):
      del kwargs
      calls.append((cmd, input_text))
      if "get" in cmd and "access-policy" in cmd:
        return CmdResult(1, "", "NotFound")
      if "create" in cmd and "token" in cmd:
        return CmdResult(0, "eyJhbGciOiJSUzI1NiJ9.fake.sig\n", "")
      return CmdResult(0, "ok", "")

    with tempfile.TemporaryDirectory() as tmp:
      tok_path = Path(tmp) / "viewer.token"
      with mock.patch("ate_kit.access_cmd.run_cmd", side_effect=fake_run):
        rc, out, err = run_cli([
            "access", "bind", "-a", "triage-lab",
            "--sa", "triage-lab:triage-viewer",
            "--role", "viewer",
            "--create-sa",
            "--token-out", str(tok_path),
            "--json",
        ])
      self.assertEqual(rc, 0, msg=err)
      data = json.loads(out)
      self.assertEqual(data["audience"], "api.ate-system.svc")
      self.assertTrue(tok_path.is_file())
      self.assertEqual(stat.S_IMODE(tok_path.stat().st_mode), 0o600)
      tok_cmd = next(c for c, _ in calls if "token" in c)
      self.assertIn("api.ate-system.svc", tok_cmd)


class TeardownCommandTests(unittest.TestCase):
  def test_teardown_refuses_without_yes_and_blocks_cluster_delete_if_pv_stuck(self):
    rc, out, _ = run_cli(["teardown", "-a", "triage-lab", "--full-cluster", "--cluster", "c1"])
    self.assertEqual(rc, 2)
    self.assertIn("Refusing to delete without `--yes`", out)

    rc, out, _ = run_cli(["teardown", "-a", "triage-lab", "--full-cluster", "--cluster", "c1", "--dry-run"])
    self.assertEqual(rc, 0)
    self.assertIn("data-postgres-0", out)

    # Confirm cluster delete is NEVER called if data-postgres-0 PV does not disappear
    calls = []

    def fake_run_stuck(cmd, **kwargs):
      del kwargs
      calls.append(cmd)
      if "get" in cmd and "pv" in cmd:
        return CmdResult(0, "pvc-123  500Gi  Bound  ate-system/data-postgres-0\n", "")
      return CmdResult(0, "", "")

    with mock.patch("ate_kit.teardown_cmd.run_cmd", side_effect=fake_run_stuck), \
         mock.patch("ate_kit.teardown_cmd.time.sleep"):
      rc, _, err = run_cli([
          "teardown", "-a", "triage-lab", "--full-cluster",
          "--cluster", "substrate-lab", "--location", "us-central1-a", "--project", "demo",
          "--pv-timeout", "0", "--yes",
      ])
    self.assertEqual(rc, 1)
    self.assertIn("Aborting cluster delete", err)
    self.assertFalse(any("clusters" in c and "delete" in c for c in calls))


class SizingCommandTests(unittest.TestCase):
  def test_sizing_math_and_3way_cost_comparison(self):
    rc, out, err = run_cli([
        "sizing",
        "--actors", "50",
        "--active-fraction", "0.10",
        "--burst", "2.5",
        "--turn-seconds", "30",
        "--actor-cpu", "500m",
        "--actor-mem", "512Mi",
        "--worker-cpu", "3",
        "--worker-mem", "10Gi",
        "--node-shape", "c3-standard-4",
        "--json",
    ])
    self.assertEqual(rc, 0, msg=err)
    data = json.loads(out)
    cap = data["capacity"]
    # min(1000, floor(10240/512)=20, floor(3/0.5)=6) = 6 slots/worker
    self.assertEqual(cap["slots_per_worker"], 6)
    self.assertEqual(cap["limiting_factor"], "cpu")
    self.assertAlmostEqual(cap["steady_running_actors"], 5.0)
    self.assertAlmostEqual(cap["peak_running_actors"], 12.5)
    # steady_workers = ceil(5.0 / (6 * 0.8)) = ceil(5.0 / 4.8) = 2
    # peak_workers = ceil(12.5 / 4.8) = 3
    self.assertEqual(cap["steady_workers"], 2)
    self.assertEqual(cap["peak_workers"], 3)
    self.assertEqual(cap["burst_standby_workers"], 1)
    cost = data["monthly_cost_usd"]
    self.assertGreater(cost["dedicated_pods_24x7"]["total_usd"], cost["static_peak_substrate"]["total_usd"])
    self.assertGreater(cost["static_peak_substrate"]["total_usd"], cost["base_plus_standby_buffer"]["total_usd"])
    self.assertGreater(cost["base_plus_standby_buffer"]["savings_vs_dedicated_pct"], 60.0)

  def test_sizing_rejects_oversized_actor(self):
    rc, _, err = run_cli([
        "sizing", "--actors", "10", "--actor-cpu", "4", "--worker-cpu", "2",
    ])
    self.assertEqual(rc, 1)
    self.assertIn("does not fit", err)


class BenchmarkCommandTests(unittest.TestCase):
  def test_benchmark_waves_503_and_before_after_compare(self):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    mode = {"fail_half": True}
    seen_headers = []

    class Handler(BaseHTTPRequestHandler):
      def log_message(self, fmt, *args):
        del fmt, args

      def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length:
          self.rfile.read(length)
        seen_headers.append(self.headers.get("ate-target-actor"))
        if mode["fail_half"] and self.path.endswith(("2/triage", "4/triage")):
          self.send_response(503)
          self.end_headers()
          self.wfile.write(b"no worker has room for the actor")
          return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"boot_id": "abc123", "app_version": "v2"}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
      with tempfile.TemporaryDirectory() as tmp:
        base_json = Path(tmp) / "before.json"
        # Baseline run with 50% 503s
        rc, out, err = run_cli([
            "benchmark",
            "--base-url", f"http://127.0.0.1:{port}",
            "--actor-prefix", "eng-",
            "--actor-count", "4",
            "--waves", "2",
            "--concurrency", "4",
            "--wave-pause", "0",
            "--target-header-atespace", "triage-bench",
            "--save-json", str(base_json),
            "--json",
        ])
        self.assertEqual(rc, 0, msg=err)
        b_data = json.loads(out)
        self.assertEqual(b_data["overall"]["requests"], 8)
        self.assertEqual(b_data["overall"]["http_503"], 4)
        self.assertAlmostEqual(b_data["overall"]["http_503_rate_pct"], 50.0)
        self.assertIn("triage-bench/eng-1", seen_headers)

        # Tuned run: 0% 503s, compare against baseline
        mode["fail_half"] = False
        rc, out, err = run_cli([
            "benchmark",
            "--base-url", f"http://127.0.0.1:{port}",
            "--actor-prefix", "eng-",
            "--actor-count", "4",
            "--waves", "2",
            "--concurrency", "4",
            "--wave-pause", "0",
            "--compare", str(base_json),
            "--fail-on-503",
        ])
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("Before vs. After Comparison", out)
        self.assertIn("50.0%", out)
        self.assertIn("0.0%", out)
    finally:
      server.shutdown()
      server.server_close()

  def test_egress_allow_jwt_and_wif_dry_run(self):
    with tempfile.TemporaryDirectory() as tmp:
      stub = Path(tmp) / "kubectl"
      stub.write_text(
          "#!/usr/bin/env bash\n"
          "if [[ \"$1\" == \"ate\" && \"$2\" == \"get\" ]]; then\n"
          "  echo 'Actor has no egress policy'\n"
          "  exit 0\n"
          "fi\n"
          "exit 0\n",
          encoding="utf-8",
      )
      stub.chmod(0o755)
      env = {"KUBECTL_BIN": str(stub)}

      # 1. allow-jwt with --http
      rc, out, err = run_cli([
          "egress", "allow-jwt", "coder-inc-201", "-a", "coding-fleet",
          "--host", "pr-gate.coding-fleet.svc.cluster.local",
          "--port", "8080", "--http",
          "--audience", "https://pr-gate.coding-fleet.svc",
          "--expiration", "900", "--dry-run", "--json",
      ], extra_env=env)
      self.assertEqual(rc, 0, msg=err)
      doc = json.loads(out)
      rule = doc["payload"]["rules"][0]
      self.assertIn("http", rule)
      rh = rule["http"]["effects"]["replaceHeaders"][0]
      self.assertEqual(rh["actorJwt"]["audiences"], ["https://pr-gate.coding-fleet.svc"])
      self.assertEqual(rh["actorJwt"]["expirationSeconds"], 900)

      # 2. allow-jwt rejects invalid expiration < 300
      rc_bad, _, _ = run_cli([
          "egress", "allow-jwt", "coder-inc-201", "-a", "coding-fleet",
          "--host", "pr-gate.coding-fleet.svc.cluster.local",
          "--audience", "https://pr-gate.coding-fleet.svc",
          "--expiration", "60", "--dry-run",
      ], extra_env=env)
      self.assertEqual(rc_bad, 2)

      # 3. allow-wif generates exact RFC 8693 Google Cloud STS tokenExchange
      rc, out, err = run_cli([
          "egress", "allow-wif", "coder-inc-201", "-a", "coding-fleet",
          "--host", "storage.googleapis.com",
          "--project-number", "123456789012",
          "--pool", "ate-pool", "--provider", "ate-idp",
          "--dry-run", "--json",
      ], extra_env=env)
      self.assertEqual(rc, 0, msg=err)
      doc = json.loads(out)
      te = doc["payload"]["rules"][0]["https"]["effects"]["replaceHeaders"][0]["tokenExchange"]
      self.assertEqual(te["tokenUrl"], "https://sts.googleapis.com/v1/token")
      self.assertEqual(
          te["subjectActorJwt"]["audiences"],
          ["https://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/ate-pool/providers/ate-idp"],
      )
      self.assertEqual(
          te["audiences"],
          ["//iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/ate-pool/providers/ate-idp"],
      )
      self.assertEqual(te["requestedTokenType"], "urn:ietf:params:oauth:token-type:access_token")

  def test_jwt_list_jwks_and_rotate_plan(self):
    # Serve mock JWKS over local HTTP
    class JwksHandler(BaseHTTPRequestHandler):
      def do_GET(self):
        payload = json.dumps({"keys": [{"kty": "EC", "kid": "kid-old-1", "alg": "ES256"}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

      def log_message(self, format, *args):
        return

    server = ThreadingHTTPServer(("127.0.0.1", 0), JwksHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
      with tempfile.TemporaryDirectory() as tmp:
        stub = Path(tmp) / "kubectl"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            "echo 'ACTIVE   KEY ID       ALGORITHM'\n"
            "echo '*        kid-old-1    ES256'\n"
            "echo '         kid-new-2    ES256'\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        rc, out, err = run_cli(["jwt", "list", "--json"], extra_env={"KUBECTL_BIN": str(stub)})
        self.assertEqual(rc, 0, msg=err)
        j = json.loads(out)
        self.assertEqual(j["count"], 2)
        self.assertTrue(j["keys"][0]["active"])
        self.assertFalse(j["keys"][1]["active"])

        jwks_out = Path(tmp) / "jwks.json"
        rc, out, err = run_cli([
            "jwt", "jwks", "--jwks-url", f"http://127.0.0.1:{port}/openid/v1/jwks",
            "--out", str(jwks_out), "--json",
        ])
        self.assertEqual(rc, 0, msg=err)
        self.assertTrue(jwks_out.is_file())
        self.assertEqual(json.loads(out)["kids"], ["kid-old-1"])

        rc, out, err = run_cli([
            "jwt", "rotate-plan", "--wif-pool", "ate-pool", "--wif-provider", "ate-idp", "--json",
        ])
        self.assertEqual(rc, 0, msg=err)
        plan = json.loads(out)
        self.assertTrue(any("update-oidc" in s["command"] for s in plan["steps"]))
    finally:
      server.shutdown()
      server.server_close()

  def test_fleet_dispatch_parallel(self):
    class FleetHandler(BaseHTTPRequestHandler):
      def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        actor = self.path.split("/")[2]
        resp = json.dumps({
            "actor": actor,
            "ticket": body.get("ticket"),
            "tests_passed": True,
            "pr_sub": f"actor/coding-fleet/{actor}",
            "jwt_kid": "kid-1234567890",
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)

      def log_message(self, format, *args):
        return

    server = ThreadingHTTPServer(("127.0.0.1", 0), FleetHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
      tasks = json.dumps([
          {"actor": "coder-inc-201", "body": {"ticket": "INC-201"}},
          {"actor": "coder-inc-202", "body": {"ticket": "INC-202"}},
          {"actor": "coder-inc-203", "body": {"ticket": "INC-203"}},
      ])
      rc, out, err = run_cli([
          "fleet", "dispatch",
          "--base-url", f"http://127.0.0.1:{port}",
          "--tasks", tasks,
          "--concurrency", "3",
          "--fail-on-error", "--json",
      ])
      self.assertEqual(rc, 0, msg=err)
      rep = json.loads(out)
      self.assertEqual(rep["ok"], 3)
      self.assertEqual(rep["failed"], 0)
      self.assertEqual(rep["results"][0]["response"]["pr_sub"], "actor/coding-fleet/coder-inc-201")
    finally:
      server.shutdown()
      server.server_close()

  def test_upgrade_plan_and_v04_validators(self):
    with tempfile.TemporaryDirectory() as tmp:
      stub = Path(tmp) / "kubectl"
      stub.write_text(
          "#!/usr/bin/env bash\n"
          "if [[ \"$1\" == \"-n\" && \"$3\" == \"get\" && \"$4\" == \"deploy\" ]]; then\n"
          "  echo '{\"spec\":{\"replicas\":2,\"template\":{\"spec\":{\"containers\":[{\"image\":\"ghcr.io/agent-substrate/substrate/ate-api-server:v1.1.0\",\"args\":[]}]}}},\"status\":{\"readyReplicas\":2}}'\n"
          "  exit 0\n"
          "fi\n"
          "if [[ \"$1\" == \"-n\" && \"$3\" == \"get\" && \"$4\" == \"ds\" ]]; then\n"
          "  echo '{\"spec\":{\"template\":{\"spec\":{\"containers\":[{\"image\":\"ghcr.io/agent-substrate/substrate/atelet:v1.1.0\"}]}}},\"status\":{\"numberReady\":3,\"desiredNumberScheduled\":3}}'\n"
          "  exit 0\n"
          "fi\n"
          "if [[ \"$1\" == \"get\" && \"$2\" == \"workerpools\" ]]; then\n"
          "  echo '{\"items\":[{\"metadata\":{\"namespace\":\"coding-fleet\",\"name\":\"warm-microvm-coders\"},\"spec\":{\"replicas\":1,\"workerImage\":\"ghcr.io/agent-substrate/substrate/ateworker-microvm:v1.1.0\",\"sandboxClasses\":[{\"name\":\"microvm\"}]}}]}'\n"
          "  exit 0\n"
          "fi\n"
          "if [[ \"$1\" == \"ate\" && \"$2\" == \"get\" && \"$3\" == \"actors\" ]]; then\n"
          "  echo '{\"items\":[]}'\n"
          "  exit 0\n"
          "fi\n"
          "exit 0\n",
          encoding="utf-8",
      )
      stub.chmod(0o755)
      rc, out, err = run_cli(["upgrade-plan", "--target-version", "v1.2.0", "--json"], extra_env={"KUBECTL_BIN": str(stub)})
      self.assertEqual(rc, 0, msg=err)
      rep = json.loads(out)
      self.assertTrue(rep["rollback_guaranteed"])
      self.assertEqual(rep["component_versions"]["ate-api-server"], "v1.1.0")
      self.assertEqual(rep["workerpools"][0]["sandbox_class"], "microvm")

      # Validate bad microvm WorkerPool (using gvisor image) + bad actorJwt exp
      bad_wp = Path(tmp) / "bad_wp.yaml"
      bad_wp.write_text(
          "apiVersion: ate.dev/v1\nkind: WorkerPool\nmetadata:\n  name: bad-mvm\nspec:\n"
          "  workerImage: ghcr.io/agent-substrate/substrate/ateworker-gvisor:v1.1.0\n"
          "  sandboxClasses:\n  - name: microvm\n",
          encoding="utf-8",
      )
      res_v = subprocess.run(
          [sys.executable, "-B", str(ROOT / "scripts" / "ate_validate.py"), str(bad_wp)],
          capture_output=True, text=True, check=False,
      )
      self.assertEqual(res_v.returncode, 1)
      self.assertIn("ateworker-microvm", res_v.stdout)

      bad_eg = Path(tmp) / "bad_eg.yaml"
      bad_eg.write_text(
          "rules:\n- https:\n    hostnames: [storage.googleapis.com]\n    effects:\n      replaceHeaders:\n"
          "      - header: Authorization\n        tokenExchange:\n          tokenUrl: http://insecure.example.com/token\n"
          "          subjectActorJwt:\n            audiences: [a]\n            expirationSeconds: 100\n",
          encoding="utf-8",
      )
      res_e = subprocess.run(
          [sys.executable, "-B", str(ROOT / "scripts" / "ate_validate.py"), str(bad_eg)],
          capture_output=True, text=True, check=False,
      )
      self.assertEqual(res_e.returncode, 1)
      self.assertIn("https://", res_e.stdout)
      self.assertIn("300 and 3600", res_e.stdout)


if __name__ == "__main__":
  unittest.main()
