"""Read-only checks for the two native GitLab SSH panel controls."""

from ipaddress import ip_address
from urllib.parse import urlsplit


PANEL_OBSERVATION_JS = """(() => {
    const field = document.querySelector('input#ssh_project_clone');
    return {
        url: location.href,
        value: field?.value,
        visible: !!field?.getClientRects().length,
        readonly: field?.readOnly,
        label: field?.closest('li')?.innerText?.trim()
    };
})()"""


def verify_clone_panel(observation, control, *, disposable_origin, source_axtree):
    """Validate an opened native panel against the original control evidence.

    The caller owns the disposable service lease and opens the panel through
    the normal GitLab UI. This function performs no navigation or execution.
    """
    origin = urlsplit(disposable_origin)
    try:
        local = ip_address(origin.hostname or "").is_private
    except ValueError:
        local = origin.hostname == "localhost"
    if (
        not local
        or origin.scheme != "http"
        or not origin.port
        or origin.username is not None
        or origin.path
        or origin.query
        or origin.fragment
    ):
        raise ValueError("Expected an explicit local disposable HTTP origin")

    project = control["project"]
    ssh_url = f"ssh://git@{control['ssh_host']}:{control['ssh_port']}/{project}.git"
    if not any(
        line.strip() == f"StaticText 'git clone {ssh_url}'"
        for line in source_axtree.splitlines()
    ):
        raise ValueError("SSH URL does not match the original control")
    expected = {
        "url": f"{disposable_origin}/{project}",
        "value": ssh_url,
        "visible": True,
        "readonly": True,
        "label": "Clone with SSH",
    }
    for key, value in expected.items():
        if observation.get(key) != value:
            raise ValueError(f"Unexpected native SSH panel field: {key}")
    return ssh_url
