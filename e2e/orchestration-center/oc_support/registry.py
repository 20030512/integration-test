from __future__ import annotations

from urllib.parse import quote, urlencode

from oc_support.http import HttpResult, request

REGISTRY_API = "/rest/v1/registry-center"


def _path_segment(value: str) -> str:
    """Percent-encode one path segment (card names may contain spaces)."""
    return quote(str(value), safe="")


class RegistryError(RuntimeError):
    """The Registry Center call could not be completed."""


class RegistryClient:
    """Client for the token-protected Registry Center agent-card API."""

    def __init__(self, base_url: str, token: str | None = None, *,
                 verify_tls: bool = False, ca_cert: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.verify_tls = verify_tls
        self.ca_cert = ca_cert

    def request(self, method: str, path: str, *, json_body=None, timeout: int = 60) -> HttpResult:
        headers = []
        if self.token:
            headers.append(f"Authorization: Bearer {self.token}")
        return request(
            method, self.base_url + path,
            json_body=json_body, headers=headers, timeout=timeout,
            verify_tls=self.verify_tls, ca_cert=self.ca_cert,
        )

    # ---- agent cards -----------------------------------------------------

    def register_cards(self, cards: list[dict]) -> HttpResult:
        """Publish AgentCards (200/201 means the store accepted them)."""
        return self.request("POST", f"{REGISTRY_API}/agent-cards", json_body={"agentCards": cards})

    def list_cards(self, *, name: str | None = None, organization: str | None = None) -> HttpResult:
        path = f"{REGISTRY_API}/agent-cards"
        query = {}
        if name is not None:
            query["name"] = name
        if organization is not None:
            query["organization"] = organization
        if query:
            path += "?" + urlencode(query)
        return self.request("GET", path)

    def get_card(self, organization: str, name: str) -> HttpResult:
        """Detail route: answers 200 with an empty agentCards list for a missing card."""
        return self.request("GET", f"{REGISTRY_API}/agent-cards/{_path_segment(organization)}/{_path_segment(name)}")

    def delete_card(self, organization: str, name: str) -> HttpResult:
        return self.request("DELETE", f"{REGISTRY_API}/agent-cards/{_path_segment(organization)}/{_path_segment(name)}")

    # ---- helpers ----------------------------------------------------------

    def cards(self) -> list[dict]:
        """Currently registered cards (the listing's agentCards list)."""
        res = self.list_cards()
        if res.status != 200:
            raise RegistryError(f"agent-card listing failed: HTTP {res.status} {res.body[:200]}")
        payload = res.json or {}
        cards = payload.get("agentCards")
        if not isinstance(cards, list):
            raise RegistryError(f"agent-card listing returned no agentCards list: {res.body[:200]}")
        return cards

    def card_identity(self, card: dict) -> tuple[str, str]:
        """(organization, name) for a stored card dict."""
        organization = card.get("provider", {}).get("organization") or card.get("org")
        name = card.get("name")
        if not organization or not name:
            raise RegistryError(f"stored card without organization/name: {card!r:.200}")
        return organization, name
