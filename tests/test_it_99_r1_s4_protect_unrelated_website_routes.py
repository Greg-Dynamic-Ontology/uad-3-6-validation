"""IT-99R1S4. The public website owns paths outside the two UAD mounts."""
import pytest
from starlette.responses import PlainTextResponse
from starlette.routing import Route, Router
from starlette.testclient import TestClient

from app.railway_routing import create_router


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("path,page", [
    ("/", "home"),
    ("/uad-other", "other"),
    ("/uad-qa-preview", "preview"),
])
def test_protect_unrelated_website_routes(scheme, path, page):
    async def unexpected_uad(scope, receive, send):
        pytest.fail(f"UAD received a website request for {scope['path']}")

    def page_handler(name):
        async def serve(request):
            return PlainTextResponse(f"{name} {request.url}")
        return serve

    website = Router(routes=[
        Route("/", page_handler("home")),
        Route("/uad-other", page_handler("other")),
        Route("/uad-qa-preview", page_handler("preview")),
    ])
    gateway = create_router(production=unexpected_uad, qa=unexpected_uad, website=website)
    url = f"{scheme}://dynamicontology.com{path}?source=website"
    with TestClient(gateway, follow_redirects=False) as client:
        response = client.get(url)
    assert response.status_code == 200
    assert response.text == f"{page} {url}"
