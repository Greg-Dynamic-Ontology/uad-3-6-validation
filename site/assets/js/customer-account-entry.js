"use strict";

const signupKey = "uad.signup.started";

function resumeSignup(invitationId) {
    const panel = document.getElementById("signup-entry");
    const form = document.getElementById("signup-details");
    const error = document.getElementById("signup-error");
    const submit = form.querySelector('button[type="submit"]');
    const code = form.elements.namedItem("activation_code");
    if (invitationId) {
        document.getElementById("signup-title").textContent = "Activate your invitation";
        panel.querySelector("p").textContent =
            "Enter the code from your invitation email and complete your account details.";
        document.getElementById("invitation-code-label").hidden = false;
        code.disabled = false;
        code.required = true;
        submit.textContent = "Activate invitation";
    }
    document.getElementById("cancel-signup").addEventListener("click", () => {
        sessionStorage.removeItem(signupKey);
    });
    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (submit.disabled) return;
        const fields = Object.fromEntries(new FormData(form));
        fields.phone_number = fields.phone_number.replace(/[+() .-]/g, "");
        if (!/^[0-9]+$/.test(fields.phone_number)) {
            error.textContent = "Enter a phone number with its country code.";
            error.hidden = false;
            return;
        }
        error.hidden = true;
        submit.disabled = true;
        try {
            const endpoint = invitationId ? "./invitations/activate" : "./account/setup";
            if (invitationId) {
                delete fields.account_type;
                fields.invitation_id = invitationId;
            }
            const response = await fetch(endpoint, {
                method: "POST", credentials: "same-origin", redirect: "error",
                headers: {"Content-Type": "application/json", Accept: "application/json"},
                body: JSON.stringify(invitationId ? fields : {user_data: fields}),
            });
            const result = await response.json();
            if (response.ok && result.landing_url === "/") {
                sessionStorage.removeItem(signupKey);
                form.reset();
                panel.hidden = true;
                await loadCustomerAccount();
                return;
            }
            error.textContent = response.status === 401
                ? "Your session expired. Return to signup and sign in again."
                : typeof result.detail === "string" ? result.detail : "Check your account details.";
        } catch (_) {
            error.textContent = "Could not confirm account setup. Please try again.";
        }
        error.hidden = false;
        submit.disabled = false;
    });
    const dialog = document.getElementById("demo-mode-disclosure");
    if (dialog.open) dialog.close("authenticated");
    document.querySelectorAll(".demo-mode-indicator, .service-hero").forEach(item => {
        item.style.display = "none";
    });
    panel.hidden = false;
    document.getElementById("signup-title").focus();
}

async function loadCustomerAccount() {
    let context;
    try {
        const response = await fetch("./account/context", {
            credentials: "same-origin", headers: {Accept: "application/json"},
        });
        if (response.status === 401) return;
        let started = 0;
        let invitationId;
        try {
            const marker = sessionStorage.getItem(signupKey) || "";
            const [timestamp, id] = marker.split(":");
            started = Number(timestamp);
            invitationId = id;
            const age = Date.now() - started;
            if (response.ok || !Number.isFinite(age) || age < 0 || age >= 30 * 60 * 1000) {
                sessionStorage.removeItem(signupKey);
                started = 0;
            }
        } catch (_) {
            // Ordinary account entry remains available with browser storage disabled.
        }
        if (started && response.status === 403 &&
                response.headers.get("X-UAD-Account-Setup") === "required") {
            resumeSignup(invitationId);
            return;
        }
        if (!response.ok) {
            const error = await response.json();
            const notice = document.getElementById("account-entry-notice");
            notice.textContent = error.detail || "Customer account access could not be loaded.";
            notice.hidden = false;
            return;
        }
        context = await response.json();
    } catch (_) {
        const notice = document.getElementById("account-entry-notice");
        notice.textContent = "Customer account access could not be loaded.";
        notice.hidden = false;
        return;
    }
    const panel = document.getElementById("authenticated-account-entry");
    const user = document.getElementById("authenticated-user");
    user.dataset.userAccountId = context.user_account_id;
    user.textContent = `Signed in as ${context.display_name}`;
    const mode = document.getElementById("operating-mode");
    if (context.phone_verification_required || context.operating_mode !== "demo") {
        document.querySelectorAll(".demo-mode-indicator").forEach(item => {
            item.hidden = true;
            item.style.display = "none";
        });
        const disclosure = document.getElementById("demo-mode-disclosure");
        if (disclosure.open) disclosure.close("authenticated");
    }
    if (context.phone_verification_required) {
        mode.textContent = "Verify your phone number before running a customer-account validation.";
        const list = document.getElementById("customer-validation-accounts");
        for (const account of context.accounts) {
            const item = document.createElement("li");
            item.textContent = account.label;
            list.append(item);
        }
        panel.hidden = false;
        return;
    }
    mode.dataset.operatingMode = context.operating_mode;
    mode.textContent = `${context.operating_mode} mode`;
    panel.hidden = false;

    const accounts = context.accounts.filter(account => account.can_validate);
    const links = document.getElementById("customer-validation-accounts");
    for (const account of accounts) {
        const item = document.createElement("li");
        const link = document.createElement("a");
        link.textContent = account.label;
        link.href = `./validation/?${new URLSearchParams({customer_account_id: account.customer_account_id})}`;
        item.append(link);
        links.append(item);
    }
    if (accounts.length) {
        const action = document.getElementById("run-validation-action");
        action.dataset.demoConsentRequired = "false";
        action.href = accounts.length === 1
            ? `./validation/?${new URLSearchParams({customer_account_id: accounts[0].customer_account_id})}`
            : "#authenticated-account-entry";
    }
}

document.addEventListener("DOMContentLoaded", loadCustomerAccount);
