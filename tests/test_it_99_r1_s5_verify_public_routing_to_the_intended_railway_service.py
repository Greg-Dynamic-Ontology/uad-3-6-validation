"""IT-99R1S5. Compare public routes against a synthetic Railway inventory offline."""
import pytest
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route, Router
from starlette.testclient import TestClient

from app.railway_routing import create_router


PUBLIC = "https://dynamicontology.com"
INVENTORY = {"/uad": "production-service", "/uad-qa": "qa-service"}


@pytest.fixture
def deployments():
    calls = []
    unavailable = set()

    def service(service_id):
        async def landing(request):
            calls.append(service_id)
            if service_id in unavailable:
                return PlainTextResponse("Unavailable", status_code=503)
            return JSONResponse({
                "service": service_id,
                "base": request.scope["root_path"],
                "account": str(request.url_for("account")),
            })

        async def account(request):
            calls.append(service_id)
            return PlainTextResponse(service_id)

        # Both deployments run the same application with identical route names.
        return Router(routes=[Route("/", landing), Route("/account", account, name="account")])

    async def website(request):
        calls.append("website")
        return PlainTextResponse("Website")

    gateway = create_router(production=service("production-service"), qa=service("qa-service"),
                            website=Router(routes=[Route("/{path:path}", website)]))
    with TestClient(gateway, base_url=PUBLIC, follow_redirects=False) as client:
        yield client, calls, unavailable


@pytest.mark.parametrize("base", INVENTORY)
def test_public_service_and_generated_url(deployments, base):
    client, calls, _ = deployments
    response = client.get(base, follow_redirects=True)
    assert response.status_code == 200
    assert str(response.url) in (PUBLIC + base, PUBLIC + base + "/")
    page = response.json()
    assert page["service"] == INVENTORY[base]
    assert page["base"] == base
    assert page["account"] == PUBLIC + base + "/account"
    linked = client.get(page["account"])
    assert linked.status_code == 200 and linked.text == INVENTORY[base]
    assert calls == [INVENTORY[base], INVENTORY[base]]


@pytest.mark.parametrize("base", INVENTORY)
def test_outage_never_falls_back(deployments, base):
    client, calls, unavailable = deployments
    unavailable.add(INVENTORY[base])
    response = client.get(base + "/")
    assert response.status_code == 503
    assert calls == [INVENTORY[base]]


@pytest.mark.parametrize("base", INVENTORY)
def test_alternate_address_cannot_reach_protected_service(deployments, base):
    client, calls, _ = deployments
    alternate = f"https://{INVENTORY[base]}.example.test"
    response = client.get(alternate + base + "/account", headers={
        "X-Forwarded-Host": "dynamicontology.com",
    })
    assert response.status_code in (400, 403, 404, 421), (
        f"Alternate address returned HTTP {response.status_code} and reached {calls}"
    )
    assert not calls
