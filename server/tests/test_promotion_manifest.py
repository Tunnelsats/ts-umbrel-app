import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
PROMOTE_SCRIPT_PATH = REPO_ROOT / "scripts" / "promote_official_store.py"
DEFAULT_SUBMISSION_URL = "https://github.com/getumbrel/umbrel-apps/pull/4919"
OFFICIAL_DEFAULT_GALLERY = ["1.webp", "2.webp", "3.webp", "4.webp"]
EXPECTED_OFFICIAL_COMMUNITY_NOTICE = (
    "🚨 **Installed TunnelSats from the TunnelSats Community App Store before November 27? "
    "Read this before updating.**\n"
    "This update replaces your app with the version from the Umbrel App Store, and your "
    "subscription won't carry over on its own. Until it's set up again, your node stays "
    "off clearnet (Tor keeps working).\n"
    "- **To stay with the Community App Store:** don't update. Uninstall TunnelSats "
    "(skip the in-app Restore step), then install TunnelSats (Community) from the "
    "TunnelSats Community App Store. Your subscription loads automatically.\n"
    "- **To switch to the Umbrel App Store version:** update, import your saved "
    "tunnelsats.conf file in the Subscribe / Import tab, then restart your Umbrel."
)


@pytest.fixture
def promote_module():
    spec = importlib.util.spec_from_file_location("promote_official_store", PROMOTE_SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def environment_map(service):
    environment = service.get("environment", {})
    if isinstance(environment, dict):
        return environment
    return dict(entry.split("=", 1) for entry in environment)


def setup_promotion_project(tmp_path):
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "scripts" / "sync.sh", project / "scripts" / "sync.sh")
    promote_script = REPO_ROOT / "scripts" / "promote_official_store.py"
    if promote_script.exists():
        shutil.copy2(promote_script, project / "scripts" / "promote_official_store.py")
    shutil.copytree(REPO_ROOT / "tunnelsats-community", project / "tunnelsats-community")
    return project


def make_fake_docker_bin(tmp_path, digest_hex_char="a"):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    fake_docker = fake_bin / "docker"
    digest = f"sha256:{digest_hex_char * 64}"
    fake_docker.write_text(
        f"#!/bin/sh\nprintf '%s\\n' 'Name: test' 'Digest: {digest}'\n",
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    return fake_bin, digest


def test_canonical_community_source_manifest_and_gitkeep_parity():
    root_compose = REPO_ROOT / "docker-compose.yml"
    assert root_compose.is_symlink()
    assert os.readlink(root_compose) == "tunnelsats-community/docker-compose.yml"

    data_gitkeep = REPO_ROOT / "tunnelsats-community" / "data" / ".gitkeep"
    runtime_gitkeep = REPO_ROOT / "tunnelsats-community" / "runtime" / ".gitkeep"
    assert data_gitkeep.exists() and data_gitkeep.stat().st_size == 0
    assert runtime_gitkeep.exists() and runtime_gitkeep.stat().st_size == 0

    compose = yaml.safe_load((REPO_ROOT / "tunnelsats-community" / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "version" not in compose
    assert "container_name" not in compose["services"]["tunnelsats-web"]
    assert "container_name" not in compose["services"]["tunnelsats-daemon"]
    proxy_env = environment_map(compose["services"]["app_proxy"])
    assert proxy_env["APP_HOST"] == "tunnelsats-community_tunnelsats-web_1"
    assert str(proxy_env["APP_PORT"]) == "9740"
    assert environment_map(compose["services"]["tunnelsats-web"])["UMBREL_APP_ID"] == "tunnelsats-community"
    assert environment_map(compose["services"]["tunnelsats-daemon"])["UMBREL_APP_ID"] == "tunnelsats-community"
    assert environment_map(compose["services"]["tunnelsats-daemon"])["RPC_BYPASS_PORTS"] == "${RPC_BYPASS_PORTS:-}"
    daemon_volumes = [str(v) for v in compose["services"]["tunnelsats-daemon"]["volumes"]]
    data_idx = daemon_volumes.index("${APP_DATA_DIR}/../tunnelsats-data:/data")
    assert daemon_volumes[data_idx + 1] == "${APP_DATA_DIR}/runtime:/run/tunnelsats"

    manifest_raw = (REPO_ROOT / "tunnelsats-community" / "umbrel-app.yml").read_text(encoding="utf-8")
    assert "\u2014" not in manifest_raw
    manifest = yaml.safe_load(manifest_raw)
    assert manifest["id"] == "tunnelsats-community"
    assert manifest["name"] == "TunnelSats (Community)"
    assert manifest["port"] == 9741
    assert manifest["tagline"] == "Run your Lightning node on clearnet without exposing your home IP"
    assert manifest["icon"] == "https://raw.githubusercontent.com/Tunnelsats/ts-umbrel-app/master/tunnelsats-community/icon.svg"
    assert manifest["gallery"] == [
        "https://raw.githubusercontent.com/Tunnelsats/ts-umbrel-app/master/tunnelsats-community/gallery/1.png",
        "https://raw.githubusercontent.com/Tunnelsats/ts-umbrel-app/master/tunnelsats-community/gallery/2.png",
        "https://raw.githubusercontent.com/Tunnelsats/ts-umbrel-app/master/tunnelsats-community/gallery/3.png",
    ]
    assert "storage" not in manifest
    assert "even before you subscribe" not in manifest["description"]
    assert "Before you activate a subscription, your node's networking is not touched." in manifest["description"]
    assert "Migrating from legacy Community TunnelSats:" in manifest["description"]
    assert "Do not run Official TunnelSats and TunnelSats (Community) simultaneously." in manifest["description"]
    assert manifest["widgets"][0]["endpoint"] == "tunnelsats-web:9740/api/local/widgets/status"
    assert manifest["widgets"][1]["endpoint"] == "tunnelsats-web:9740/api/local/widgets/overview"
    assert manifest["widgets"][1]["example"]["progressLabel"] == "14.2 / 100 GB (14%)"
    assert manifest["widgets"][1]["example"]["progress"] == 0.14

    # Legacy tunnelsats/ conflict-guard stub has been retired now that Official Store >= v3.6.4 is live
    assert not (REPO_ROOT / "tunnelsats").exists()


def test_promotion_generates_linter_compatible_split_manifest(tmp_path):
    project = setup_promotion_project(tmp_path)
    store = tmp_path / "umbrel-apps"
    store.mkdir()
    fake_bin, digest = make_fake_docker_bin(tmp_path, "a")

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
            "SUBMISSION_URL": DEFAULT_SUBMISSION_URL,
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    target_dir = store / "tunnelsats"
    assert not (target_dir / "scripts").exists()
    assert not (target_dir / "icon.svg").exists()
    assert not (target_dir / "gallery").exists()
    assert (target_dir / "data" / ".gitkeep").stat().st_size == 0
    assert (target_dir / "runtime" / ".gitkeep").stat().st_size == 0

    compose = yaml.safe_load((target_dir / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "version" not in compose
    services = compose["services"]
    proxy_environment = environment_map(services["app_proxy"])

    assert proxy_environment["APP_HOST"] == "tunnelsats_tunnelsats-web_1"
    assert str(proxy_environment["APP_PORT"]) == "9740"
    assert "PROXY_AUTH_ADD" not in proxy_environment
    assert "PROXY_AUTH_WHITELIST" not in proxy_environment
    assert services["tunnelsats-web"].get("network_mode") != "host"
    assert services["tunnelsats-daemon"]["network_mode"] == "host"

    expected_suffix = f"@{digest}"
    assert services["tunnelsats-web"]["image"].endswith(expected_suffix)
    assert services["tunnelsats-daemon"]["image"].endswith(expected_suffix)
    assert "container_name" not in services["tunnelsats-web"]
    assert "container_name" not in services["tunnelsats-daemon"]
    assert services["tunnelsats-web"]["user"] == "1000:1000"
    assert services["tunnelsats-web"]["cap_drop"] == ["ALL"]
    assert services["tunnelsats-web"]["security_opt"] == ["no-new-privileges:true"]
    assert services["tunnelsats-web"]["volumes"] == [
        "${APP_DATA_DIR}/data:/data",
        "${APP_DATA_DIR}/runtime:/run/tunnelsats",
    ]
    assert services["tunnelsats-daemon"]["cap_add"] == ["NET_ADMIN"]
    assert "security_opt" not in services["tunnelsats-daemon"]

    web_environment = environment_map(services["tunnelsats-web"])
    assert "UMBREL_APP_ID" not in web_environment
    daemon_environment = environment_map(services["tunnelsats-daemon"])
    assert "UMBREL_APP_ID" not in daemon_environment
    assert daemon_environment["SECURE_MODE"] == "true"
    assert daemon_environment["RPC_BYPASS_PORTS"] == "${RPC_BYPASS_PORTS:-}"
    daemon_volumes = [str(volume) for volume in services["tunnelsats-daemon"]["volumes"]]
    assert daemon_volumes == [
        "${APP_DATA_DIR}/data:/data",
        "${APP_DATA_DIR}/runtime:/run/tunnelsats",
        "${APP_DATA_DIR}/../lightning/data/lnd:/lightning-data/lnd:ro",
        "${APP_DATA_DIR}/../core-lightning/data/lightningd:/lightning-data/cln:ro",
    ]

    source_manifest_raw = (project / "tunnelsats-community" / "umbrel-app.yml").read_text(encoding="utf-8")
    source_manifest = yaml.safe_load(source_manifest_raw)
    promoted_manifest_raw = (target_dir / "umbrel-app.yml").read_text(encoding="utf-8")
    promoted_compose_raw = (target_dir / "docker-compose.yml").read_text(encoding="utf-8")
    assert "\u2014" not in source_manifest_raw
    assert "\u2014" not in promoted_manifest_raw
    assert "\u2014" not in promoted_compose_raw
    assert "releaseNotes: |-\n" in promoted_manifest_raw
    assert all(line == line.rstrip(" \t") for line in promoted_manifest_raw.splitlines())

    promoted_manifest = yaml.safe_load(promoted_manifest_raw)
    assert promoted_manifest["id"] == "tunnelsats"
    assert promoted_manifest["storage"] == {"dataRoot": "data"}
    assert promoted_manifest["name"] == "TunnelSats"
    assert promoted_manifest["port"] == 9739
    assert promoted_manifest["version"] == source_manifest["version"]
    assert promoted_manifest["tagline"] == source_manifest["tagline"]
    assert "After you activate it, the app shows the settings" in promoted_manifest["description"]
    assert "Uninstalling also deletes your WireGuard config" in promoted_manifest["description"]
    assert "tunnelsats-data" not in promoted_manifest["description"]
    assert "tunnelsats-community" not in promoted_manifest["description"]
    assert "TunnelSats (Community)" not in promoted_manifest["description"]
    assert "Migrating from legacy Community" not in promoted_manifest["description"]
    expected_release_notes = (
        f"{EXPECTED_OFFICIAL_COMMUNITY_NOTICE}\n\n"
        f"**What's new:** {source_manifest['releaseNotes']}\n\n"
        f"Full release notes: https://github.com/Tunnelsats/ts-umbrel-app/releases/tag/v{source_manifest['version']}"
    )
    assert promoted_manifest["releaseNotes"] == expected_release_notes
    assert "icon" not in promoted_manifest
    assert promoted_manifest["gallery"] == OFFICIAL_DEFAULT_GALLERY
    assert promoted_manifest["widgets"] == source_manifest["widgets"]
    assert promoted_manifest["submitter"] == "Tunnelsats"
    assert promoted_manifest["submission"] == DEFAULT_SUBMISSION_URL

    keys = list(promoted_manifest.keys())
    assert keys.index("storage") == keys.index("id") + 1
    assert keys[-2:] == ["submitter", "submission"]


def test_promotion_defaults_submission_url_and_preserves_existing_official_gallery(tmp_path):
    project = setup_promotion_project(tmp_path)
    store = tmp_path / "umbrel-apps"
    existing_target = store / "tunnelsats"
    existing_target.mkdir(parents=True)
    custom_gallery = ["1.webp", "2.webp", "3.webp", "4.webp", "5.webp"]
    (existing_target / "umbrel-app.yml").write_text(
        yaml.safe_dump({"id": "tunnelsats", "gallery": custom_gallery}),
        encoding="utf-8",
    )
    fake_bin, _ = make_fake_docker_bin(tmp_path, "c")

    environment = os.environ.copy()
    environment.pop("SUBMISSION_URL", None)
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    promoted_manifest = yaml.safe_load((existing_target / "umbrel-app.yml").read_text(encoding="utf-8"))
    assert promoted_manifest["submission"] == DEFAULT_SUBMISSION_URL
    assert promoted_manifest["submitter"] == "Tunnelsats"
    assert promoted_manifest["gallery"] == custom_gallery


@pytest.mark.parametrize(
    "existing_gallery",
    [
        [],
        ["https://raw.githubusercontent.com/Tunnelsats/ts-umbrel-app/master/tunnelsats/gallery/1.png"],
        ["../escape.webp"],
        ["1.webp", "1.webp"],
    ],
    ids=["empty_gallery", "remote_url_gallery", "traversal_gallery", "duplicate_gallery"],
)
def test_promotion_ignores_invalid_or_empty_existing_gallery(tmp_path, existing_gallery):
    project = setup_promotion_project(tmp_path)
    store = tmp_path / "umbrel-apps"
    existing_target = store / "tunnelsats"
    existing_target.mkdir(parents=True)
    (existing_target / "umbrel-app.yml").write_text(
        yaml.safe_dump({"id": "tunnelsats", "gallery": existing_gallery}),
        encoding="utf-8",
    )
    fake_bin, _ = make_fake_docker_bin(tmp_path, "d")

    environment = os.environ.copy()
    environment.pop("SUBMISSION_URL", None)
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    promoted_manifest = yaml.safe_load((existing_target / "umbrel-app.yml").read_text(encoding="utf-8"))
    assert promoted_manifest["gallery"] == OFFICIAL_DEFAULT_GALLERY


def test_promotion_dry_run_previews_diff_without_modifying_target(tmp_path):
    project = setup_promotion_project(tmp_path)
    store = tmp_path / "umbrel-apps"
    existing_target = store / "tunnelsats"
    existing_target.mkdir(parents=True)
    original_manifest = yaml.safe_dump({"id": "tunnelsats", "gallery": ["1.webp", "2.webp"]})
    (existing_target / "umbrel-app.yml").write_text(original_manifest, encoding="utf-8")
    (existing_target / "docker-compose.yml").write_text("sentinel: keep\n", encoding="utf-8")
    fake_bin, _ = make_fake_docker_bin(tmp_path, "e")

    environment = os.environ.copy()
    environment.pop("SUBMISSION_URL", None)
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote", "--dry-run"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "tunnelsats_tunnelsats-web_1" in result.stdout
    assert "2.webp" in result.stdout
    assert (existing_target / "umbrel-app.yml").read_text(encoding="utf-8") == original_manifest
    assert (existing_target / "docker-compose.yml").read_text(encoding="utf-8") == "sentinel: keep\n"


def test_promotion_fails_closed_on_source_compose_drift_without_modifying_target(tmp_path):
    project = setup_promotion_project(tmp_path)
    compose_path = project / "tunnelsats-community" / "docker-compose.yml"
    compose_data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    compose_data["services"]["tunnelsats-web"]["user"] = "0:0"
    compose_path.write_text(yaml.safe_dump(compose_data), encoding="utf-8")

    store = tmp_path / "umbrel-apps"
    sentinel = store / "tunnelsats" / "docker-compose.yml"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("sentinel: unchanged\n", encoding="utf-8")
    fake_bin, _ = make_fake_docker_bin(tmp_path, "f")

    environment = os.environ.copy()
    environment.pop("SUBMISSION_URL", None)
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == "sentinel: unchanged\n"


def test_promotion_falls_back_to_docker_hub_api_when_docker_cli_unavailable(tmp_path):
    project = setup_promotion_project(tmp_path)

    store = tmp_path / "umbrel-apps"
    store.mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text("#!/bin/sh\nexit 127\n", encoding="utf-8")
    fake_docker.chmod(0o755)

    expected_digest = "sha256:" + ("b" * 64)
    fake_curl = fake_bin / "curl"
    fake_curl.write_text(
        f"#!/bin/sh\nprintf '%s\\n' '{{\"digest\": \"{expected_digest}\"}}'\n",
        encoding="utf-8",
    )
    fake_curl.chmod(0o755)

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
            "SUBMISSION_URL": DEFAULT_SUBMISSION_URL,
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    compose = yaml.safe_load((store / "tunnelsats" / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert services["tunnelsats-web"]["image"].endswith(f"@{expected_digest}")
    assert services["tunnelsats-daemon"]["image"].endswith(f"@{expected_digest}")


@pytest.mark.parametrize(
    "curl_script",
    [
        "#!/bin/sh\nexit 22\n",
        "#!/bin/sh\nprintf '%s\\n' '{}'\n",
        "#!/bin/sh\nprintf '%s\\n' '{\"digest\": \"sha256:not-a-valid-hex-digest\"}'\n",
    ],
    ids=["curl_error", "missing_digest", "malformed_digest"],
)
def test_promotion_aborts_without_modifying_store_when_digest_lookup_fails(
    tmp_path, curl_script
):
    project = setup_promotion_project(tmp_path)

    store = tmp_path / "umbrel-apps"
    store.mkdir()
    sentinel = store / "tunnelsats" / "docker-compose.yml"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("sentinel: unchanged\n", encoding="utf-8")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text("#!/bin/sh\nexit 127\n", encoding="utf-8")
    fake_docker.chmod(0o755)

    fake_curl = fake_bin / "curl"
    fake_curl.write_text(curl_script, encoding="utf-8")
    fake_curl.chmod(0o755)

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
            "SUBMISSION_URL": DEFAULT_SUBMISSION_URL,
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == "sentinel: unchanged\n"


def test_community_and_official_descriptions_match_respective_uninstall_storage_and_mode(
    tmp_path,
):
    source_manifest = yaml.safe_load(
        (REPO_ROOT / "tunnelsats-community" / "umbrel-app.yml").read_text(encoding="utf-8")
    )
    community_desc = source_manifest["description"]
    assert "tunnelsats-data" in community_desc
    assert "Uninstalling also deletes your WireGuard config" not in community_desc

    project = setup_promotion_project(tmp_path)
    store = tmp_path / "umbrel-apps"
    store.mkdir()
    fake_bin, _ = make_fake_docker_bin(tmp_path, "d")
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "UMBREL_APPS_DIR": str(store),
        }
    )
    result = subprocess.run(
        ["bash", str(project / "scripts" / "sync.sh"), "promote"],
        cwd=project,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    official_manifest = yaml.safe_load(
        (store / "tunnelsats" / "umbrel-app.yml").read_text(encoding="utf-8")
    )
    official_desc = official_manifest["description"]
    assert "Uninstalling also deletes your WireGuard config" in official_desc
    assert "After you activate it, the app shows the settings" in official_desc
    assert "tunnelsats-data" not in official_desc
    assert "tunnelsats-community" not in official_desc
    assert "TunnelSats (Community)" not in official_desc
    assert "On the Community App Store" not in official_desc
    assert "Migrating from legacy Community" not in official_desc


def test_promotion_rejects_legacy_tunnelsats_stub_and_community_description_leaks(tmp_path):
    promote_script = REPO_ROOT / "scripts" / "promote_official_store.py"
    target = tmp_path / "out"
    digest = "sha256:" + ("9" * 64)

    # Synthesizing a legacy id: tunnelsats source directory must fail closed
    legacy_stub = tmp_path / "legacy-tunnelsats-stub"
    shutil.copytree(REPO_ROOT / "tunnelsats-community", legacy_stub)
    legacy_manifest_path = legacy_stub / "umbrel-app.yml"
    legacy_manifest = yaml.safe_load(legacy_manifest_path.read_text(encoding="utf-8"))
    legacy_manifest["id"] = "tunnelsats"
    legacy_manifest_path.write_text(yaml.safe_dump(legacy_manifest), encoding="utf-8")

    stub_res = subprocess.run(
        [
            "python3",
            str(promote_script),
            "--source-dir",
            str(legacy_stub),
            "--target-dir",
            str(target),
            "--version",
            "3.6.5",
            "--digest",
            digest,
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert stub_res.returncode != 0
    assert "tunnelsats-community" in stub_res.stderr
    assert not target.exists()

    # Stray community-only text in description must fail closed
    bad_source = tmp_path / "bad-source"
    shutil.copytree(REPO_ROOT / "tunnelsats-community", bad_source)
    manifest_path = bad_source / "umbrel-app.yml"
    manifest_data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest_data["description"] += "\n\nExtra stray mention of tunnelsats-community."
    manifest_path.write_text(yaml.safe_dump(manifest_data), encoding="utf-8")

    leak_res = subprocess.run(
        [
            "python3",
            str(promote_script),
            "--source-dir",
            str(bad_source),
            "--target-dir",
            str(target),
            "--version",
            "3.6.5",
            "--digest",
            digest,
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert leak_res.returncode != 0
    assert "forbidden community token" in leak_res.stderr
    assert not target.exists()


def test_promotion_no_community_notice_flag_omits_migration_prefix(tmp_path):
    promote_script = REPO_ROOT / "scripts" / "promote_official_store.py"
    target = tmp_path / "out"
    digest = "sha256:" + ("7" * 64)
    source_manifest = yaml.safe_load(
        (REPO_ROOT / "tunnelsats-community" / "umbrel-app.yml").read_text(encoding="utf-8")
    )

    res = subprocess.run(
        [
            "python3",
            str(promote_script),
            "--source-dir",
            str(REPO_ROOT / "tunnelsats-community"),
            "--target-dir",
            str(target),
            "--version",
            "3.6.5",
            "--digest",
            digest,
            "--no-community-notice",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    promoted_raw = (target / "umbrel-app.yml").read_text(encoding="utf-8")
    assert "releaseNotes: |-\n" in promoted_raw
    assert "\u2014" not in promoted_raw
    promoted = yaml.safe_load(promoted_raw)
    assert promoted["releaseNotes"] == (
        f"**What's new:** {source_manifest['releaseNotes']}\n\n"
        "Full release notes: https://github.com/Tunnelsats/ts-umbrel-app/releases/tag/v3.6.5"
    )
    assert "Installed TunnelSats from the TunnelSats Community App Store before November 27?" not in promoted["releaseNotes"]


def test_promotion_preserves_multiline_and_bulleted_release_notes(promote_module):
    source_manifest = yaml.safe_load(
        (REPO_ROOT / "tunnelsats-community" / "umbrel-app.yml").read_text(encoding="utf-8")
    )
    bulleted = (
        "- Fixes Core Lightning (CLN v26.06+) setup instructions.   \r\n"
        "- Automatically detects Core Lightning's default port 9735.\r\n"
        "\r\n\r\n\r\n"
        "- Makes modals fit cleanly on laptop and mobile screens.  "
    )
    source_manifest["releaseNotes"] = bulleted

    rendered = promote_module.render_official_manifest(
        source_manifest,
        "3.6.5",
        DEFAULT_SUBMISSION_URL,
        OFFICIAL_DEFAULT_GALLERY,
        include_community_notice=True,
    )
    assert "releaseNotes: |-\n" in rendered
    assert "\u2014" not in rendered
    assert all(line == line.rstrip(" \t") for line in rendered.splitlines())

    parsed = yaml.safe_load(rendered)
    assert parsed["releaseNotes"] == (
        f"{EXPECTED_OFFICIAL_COMMUNITY_NOTICE}\n\n"
        "**What's new:**\n"
        "- Fixes Core Lightning (CLN v26.06+) setup instructions.\n"
        "- Automatically detects Core Lightning's default port 9735.\n\n"
        "- Makes modals fit cleanly on laptop and mobile screens.\n\n"
        "Full release notes: https://github.com/Tunnelsats/ts-umbrel-app/releases/tag/v3.6.5"
    )

    # Single-line bullet also puts a newline after **What's new:** so Markdown renders a list
    single_bullet = promote_module.adapt_release_notes_for_official_store(
        "- Single bullet fix",
        version="v3.6.5",
        repo_url="https://github.com/Tunnelsats/ts-umbrel-app.git/",
        include_community_notice=False,
    )
    assert single_bullet == (
        "**What's new:**\n"
        "- Single bullet fix\n\n"
        "Full release notes: https://github.com/Tunnelsats/ts-umbrel-app/releases/tag/v3.6.5"
    )

    # Fallback repo URL when repo_url is omitted or blank
    fallback = promote_module.adapt_release_notes_for_official_store(
        "Summary change.",
        version="3.6.5",
        repo_url="",
        include_community_notice=False,
    )
    assert fallback == (
        "**What's new:** Summary change.\n\n"
        "Full release notes: https://github.com/Tunnelsats/ts-umbrel-app/releases/tag/v3.6.5"
    )


def test_adapt_release_notes_is_idempotent(promote_module):
    for raw in (
        "Single line summary.",
        "- Bullet one\n- Bullet two",
    ):
        for include_notice in (True, False):
            first = promote_module.adapt_release_notes_for_official_store(
                raw,
                version="3.6.5",
                repo_url="https://github.com/Tunnelsats/ts-umbrel-app",
                include_community_notice=include_notice,
            )
            second = promote_module.adapt_release_notes_for_official_store(
                first,
                version="3.6.5",
                repo_url="https://github.com/Tunnelsats/ts-umbrel-app",
                include_community_notice=include_notice,
            )
            assert second == first

    # Pre-formatted sections are not duplicated when partially present
    already_has_notice = f"{EXPECTED_OFFICIAL_COMMUNITY_NOTICE}\n\nSummary fix."
    adapted_notice = promote_module.adapt_release_notes_for_official_store(
        already_has_notice,
        version="3.6.5",
        include_community_notice=True,
    )
    assert adapted_notice.count("before November 27?") == 1
    assert "**What's new:** Summary fix." in adapted_notice
    assert adapted_notice.count("Full release notes:") == 1

    already_has_whats_new = "**What's new:**\n- Fix A\n- Fix B"
    adapted_whats_new = promote_module.adapt_release_notes_for_official_store(
        already_has_whats_new,
        version="3.6.5",
        include_community_notice=True,
    )
    assert adapted_whats_new.count("**What's new:**") == 1
    assert adapted_whats_new.endswith(
        "Full release notes: https://github.com/Tunnelsats/ts-umbrel-app/releases/tag/v3.6.5"
    )

    already_has_link = "Summary fix.\n\nFull release notes: https://example.com/releases/tag/v3.6.5"
    adapted_link = promote_module.adapt_release_notes_for_official_store(
        already_has_link,
        version="3.6.5",
        include_community_notice=False,
    )
    assert adapted_link == (
        "**What's new:** Summary fix.\n\n"
        "Full release notes: https://example.com/releases/tag/v3.6.5"
    )

    # Passing include_community_notice=False strips an existing notice cleanly
    stripped_notice = promote_module.adapt_release_notes_for_official_store(
        adapted_notice,
        version="3.6.5",
        include_community_notice=False,
    )
    assert "before November 27?" not in stripped_notice
    assert stripped_notice == (
        "**What's new:** Summary fix.\n\n"
        "Full release notes: https://github.com/Tunnelsats/ts-umbrel-app/releases/tag/v3.6.5"
    )


@pytest.mark.parametrize("empty_notes", ["", "   \n  \t  ", None], ids=["empty", "whitespace", "none"])
def test_promotion_handles_empty_release_notes_with_and_without_community_notice(
    promote_module, empty_notes
):
    source_manifest = yaml.safe_load(
        (REPO_ROOT / "tunnelsats-community" / "umbrel-app.yml").read_text(encoding="utf-8")
    )
    source_manifest["releaseNotes"] = empty_notes

    rendered_with_notice = promote_module.render_official_manifest(
        source_manifest,
        "3.6.5",
        DEFAULT_SUBMISSION_URL,
        OFFICIAL_DEFAULT_GALLERY,
        include_community_notice=True,
    )
    assert "releaseNotes: |-\n" in rendered_with_notice
    parsed_with_notice = yaml.safe_load(rendered_with_notice)
    assert parsed_with_notice["releaseNotes"] == EXPECTED_OFFICIAL_COMMUNITY_NOTICE
    assert "**What's new:**" not in parsed_with_notice["releaseNotes"]
    assert "Full release notes:" not in parsed_with_notice["releaseNotes"]

    rendered_without_notice = promote_module.render_official_manifest(
        source_manifest,
        "3.6.5",
        DEFAULT_SUBMISSION_URL,
        OFFICIAL_DEFAULT_GALLERY,
        include_community_notice=False,
    )
    assert 'releaseNotes: ""\n' in rendered_without_notice
    parsed_without_notice = yaml.safe_load(rendered_without_notice)
    assert parsed_without_notice["releaseNotes"] == ""


def test_promotion_fails_closed_on_em_dash_in_manifest_or_compose(tmp_path, promote_module):
    source_manifest = yaml.safe_load(
        (REPO_ROOT / "tunnelsats-community" / "umbrel-app.yml").read_text(encoding="utf-8")
    )
    source_compose = yaml.safe_load(
        (REPO_ROOT / "tunnelsats-community" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    digest = "sha256:" + ("8" * 64)

    bad_notes_manifest = dict(source_manifest)
    bad_notes_manifest["releaseNotes"] = "Fix CLN \u2014 better diagnostics"
    with pytest.raises(ValueError, match=r"U\+2014"):
        promote_module.render_official_manifest(
            bad_notes_manifest,
            "3.6.5",
            DEFAULT_SUBMISSION_URL,
            OFFICIAL_DEFAULT_GALLERY,
        )

    bad_desc_manifest = dict(source_manifest)
    bad_desc_manifest["description"] = source_manifest["description"] + "\n\nNote \u2014 detail."
    with pytest.raises(ValueError, match=r"U\+2014"):
        promote_module.render_official_manifest(
            bad_desc_manifest,
            "3.6.5",
            DEFAULT_SUBMISSION_URL,
            OFFICIAL_DEFAULT_GALLERY,
        )

    bad_compose = yaml.safe_load(yaml.safe_dump(source_compose))
    bad_compose["services"]["tunnelsats-web"]["environment"].append("EXTRA_NOTE=foo \u2014 bar")
    with pytest.raises(ValueError, match=r"U\+2014"):
        promote_module.render_official_compose(bad_compose, "3.6.5", digest)

    # CLI must also fail closed without creating target directory
    bad_source = tmp_path / "em-dash-source"
    shutil.copytree(REPO_ROOT / "tunnelsats-community", bad_source)
    manifest_path = bad_source / "umbrel-app.yml"
    manifest_data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest_data["releaseNotes"] = "Release note \u2014 forbidden em dash"
    manifest_path.write_text(yaml.safe_dump(manifest_data, allow_unicode=True), encoding="utf-8")
    target = tmp_path / "out-em-dash"

    res = subprocess.run(
        [
            "python3",
            str(PROMOTE_SCRIPT_PATH),
            "--source-dir",
            str(bad_source),
            "--target-dir",
            str(target),
            "--version",
            "3.6.5",
            "--digest",
            digest,
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "U+2014" in res.stderr
    assert not target.exists()


def test_format_literal_block_round_trips_and_avoids_trailing_whitespace(promote_module):
    assert promote_module._format_literal_block("releaseNotes", "") == 'releaseNotes: ""'

    multi = "Line one\n\n- Bullet A\n- Bullet B"
    block = promote_module._format_literal_block("releaseNotes", multi)
    assert block.startswith("releaseNotes: |-\n")
    assert all(line == line.rstrip(" \t") for line in block.splitlines())
    assert yaml.safe_load(block + "\n")["releaseNotes"] == multi

    indented = "  Indented first line\nSecond line"
    indented_block = promote_module._format_literal_block("releaseNotes", indented)
    assert indented_block.startswith("releaseNotes: |-2\n")
    assert yaml.safe_load(indented_block + "\n")["releaseNotes"] == indented

