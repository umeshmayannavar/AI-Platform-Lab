"""Static security checks for Docker Compose configuration."""

from pathlib import Path
import subprocess

import yaml


ROOT = Path(__file__).resolve().parents[1]


def _compose_config() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def test_all_host_published_ports_bind_to_loopback():
    services = _compose_config()["services"]
    expected_services = {
        "api",
        "litellm",
        "ollama",
        "qdrant",
        "open-webui",
        "prometheus",
        "grafana",
    }

    published_services = {
        name for name, service in services.items() if service.get("ports")
    }
    assert published_services == expected_services
    for service in services.values():
        for port in service.get("ports", []):
            assert isinstance(port, str)
            assert port.startswith("127.0.0.1:")


def test_qdrant_grpc_is_not_published_to_the_host():
    qdrant_ports = _compose_config()["services"]["qdrant"]["ports"]

    assert len(qdrant_ports) == 1
    assert qdrant_ports[0].endswith("${QDRANT_HTTP_CONTAINER_PORT:-6333}")


def test_litellm_and_grafana_credentials_are_required_and_not_defaulted():
    services = _compose_config()["services"]
    required_litellm_key = "${LITELLM_API_KEY:?Set LITELLM_API_KEY in .env}"
    required_grafana_password = (
        "${GRAFANA_ADMIN_PASSWORD:?Set GRAFANA_ADMIN_PASSWORD in .env}"
    )

    assert services["api"]["environment"]["LITELLM_API_KEY"] == required_litellm_key
    assert services["litellm"]["environment"]["LITELLM_API_KEY"] == required_litellm_key
    assert (
        services["grafana"]["environment"]["GF_SECURITY_ADMIN_PASSWORD"]
        == required_grafana_password
    )

    litellm_config = yaml.safe_load((ROOT / "config/litellm.yaml").read_text())
    assert litellm_config["general_settings"]["master_key"] == "os.environ/LITELLM_API_KEY"

    example = (ROOT / ".env.example").read_text().splitlines()
    for name in ("LITELLM_API_KEY", "GRAFANA_ADMIN_PASSWORD"):
        assignments = [line for line in example if line.startswith(f"{name}=")]
        assert assignments == [f"{name}="]


def test_llm_and_embedding_clients_use_the_shared_required_key():
    for path in ("src/ai_platform/llm.py", "src/ai_platform/embeddings/client.py"):
        source = (ROOT / path).read_text()
        assert "api_key=settings.litellm.api_key" in source


def test_service_urls_use_compose_network_dns_names():
    services = _compose_config()["services"]

    assert services["api"]["environment"]["LITELLM_URL"].startswith("http://litellm:")
    assert services["api"]["environment"]["QDRANT_HOST"] == "qdrant"
    assert services["litellm"]["volumes"]
    litellm_config = yaml.safe_load((ROOT / "config/litellm.yaml").read_text())
    assert all(
        model["litellm_params"]["api_base"].startswith("http://ollama:")
        for model in litellm_config["model_list"]
    )
    assert services["open-webui"]["environment"]["OLLAMA_BASE_URL"].startswith(
        "http://ollama:"
    )
    prometheus_config = yaml.safe_load(
        (ROOT / "docker/prometheus/prometheus.yml").read_text()
    )
    api_job = next(
        job
        for job in prometheus_config["scrape_configs"]
        if job["job_name"] == "ai-platform-api"
    )
    targets = [
        target
        for group in api_job["static_configs"]
        for target in group["targets"]
    ]
    assert api_job["metrics_path"] == "/metrics"
    assert targets == ["api:8000"]

    grafana_config = yaml.safe_load(
        (ROOT / "docker/grafana/provisioning/datasources/prometheus.yml").read_text()
    )
    prometheus_datasource = next(
        datasource
        for datasource in grafana_config["datasources"]
        if datasource["name"] == "Prometheus"
    )
    assert prometheus_datasource["url"] == "http://prometheus:9090"


def test_environment_file_is_ignored_by_git():
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", ".env"],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode == 0
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", ".env"],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode == 0

    assert ignored and not tracked, ".env must be ignored by Git and not tracked"
