"""Public pages for customer-onboarding invitations (IT-73R2).

The onboarding page is public: anyone holding the link can open it. So it
never shows the invited email address or the activation code, and opening
it changes nothing (it does not activate the invitation or create an
account, membership or credits).

Implemented: IT-73R2S2 (open the invitation onboarding link).
Left open: what an unknown, expired or used invitation shows (IT-73R3, IS-5).
The invitation query value is accepted but not yet looked up or echoed.
"""

from fastapi import APIRouter
from fastapi.responses import HTMLResponse


router = APIRouter()


_ONBOARDING_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>UAD — Accept your invitation</title>
<link rel="stylesheet" href="/assets/css/site.css">
</head>
<body>
<main class="content-section">
<h1>UAD 3.6 Validation</h1>
<h2>Accept your invitation</h2>
<p>You have been invited to become a UAD customer. To accept the invitation,
sign in to UAD using the email address that received this invitation.</p>
<ol>
<li>Select <a href="/login">Sign in to UAD</a>.</li>
<li>If you do not have a UAD sign-in yet, create one with that email address.
If you already have one for that email address, use your existing sign-in.</li>
<li>Verify the email address if you are asked to.</li>
<li>On your first sign-in, enter the activation code from your invitation
email.</li>
</ol>
<p>Opening this page does not activate the invitation.</p>
</main>
</body>
</html>"""


@router.get("/invitations/onboard", response_class=HTMLResponse)
def invitation_onboarding_page():
    """Show how to sign in and activate; changes no state."""
    return HTMLResponse(_ONBOARDING_PAGE, headers={"Cache-Control": "no-store"})
