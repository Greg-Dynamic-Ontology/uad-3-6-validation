"use strict";

// Remember the link in this tab only. Authentication and redemption are separate.
document.querySelector('a[href="/login"]').addEventListener("click", event => {
    const id = new URLSearchParams(location.search).get("invitation");
    try {
        sessionStorage.removeItem("uad.signup.started");
        if (!id || !/^[0-9a-f-]{36}$/i.test(id)) {
            throw new Error("Invalid invitation link");
        }
        sessionStorage.setItem("uad.signup.started", Date.now() + ":" + id);
    } catch (_) {
        event.preventDefault();
        const notice = document.createElement("p");
        notice.setAttribute("role", "alert");
        notice.textContent = "Open the original invitation link in a browser with session storage enabled.";
        event.currentTarget.replaceWith(notice);
    }
});
