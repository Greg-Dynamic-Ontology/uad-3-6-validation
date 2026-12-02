# IT-66BR2S1 — Diagnose the sign-in callback and rerun the test

Use Windows Command Prompt commands. Local runs the server; Local (3) runs the test. Leave Local (2) alone. Use one API key for this run and note which mSecure record supplied it, without recording the key.

| What you type | What you See | What you do next |
|---|---|---|
| **1. Local (3):** If a test is running, press **Ctrl+C**. | The command prompt returns. | Next |
| **2. Local:** If the server is running, press **Ctrl+C**. Answer **Y** if asked `Terminate batch job (Y/N)?`. If the batch displays `Press any key to continue`, press Enter. | The command prompt returns. | Next |
| **3. PyCharm:** Open `C:\Users\grego\projects\uad-3-6-validation\app\main.py`. Replace its complete contents with the supplied `main.py` and press **Ctrl+S**. | Searching this file for `WorkOS callback failed` finds the new diagnostic logging code. | Next |
| **4. Local:** Type `cd /d C:\Users\grego\projects\uad-3-6-validation` | The prompt shows the project directory. | Next |
| **5. Local:** Type `set "WORKOS_CLIENT_ID=client_01M4EG78Y1818NS2BSN2DT5GVR"` | No output. | Next |
| **6. Local:** Type `set "WORKOS_REDIRECT_URI=http://localhost:4000/auth/callback"` | No output. | Next |
| **7. Local:** Type `for /f "delims=" %K in ('.venv\Scripts\python.exe -B -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"') do @set "WORKOS_COOKIE_PASSWORD=%K"` | The prompt returns without an error. This supplies a valid session-encryption key to the launcher. | Next |
| **8. Local:** Type `set "WORKOS_API_KEY="` | No output. The next launch will ask for the API key. | Next |
| **9. Local:** Type `run-app-user.bat` | The launcher asks `WorkOS test API key (hidden):`. | Next |
| **10. Local:** Paste the selected API key and press Enter. | The key remains hidden. Look for `Application startup complete` and port **4000**. | Next |
| **11. Local (3):** Type `cd /d C:\Users\grego\projects\uad-3-6-validation` | The prompt shows the project directory. | Next |
| **12. Local (3):** Type `.venv\Scripts\python.exe -B -m pytest tests\test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result.py -q -s --tb=short -p no:cacheprovider` | The test starts and opens a browser. If it fails before opening the browser, Local (3) shows the failure. | If a browser opens, Next. Otherwise record the Local (3) failure and stop. |
| **13. Browser opened by the test:** Enter `developer@dynamicontology.com`, continue, and enter that account's password. Enter the newest verification code from PrivateEmail if requested. Complete sign-in promptly; this test currently allows three minutes. | The browser either returns to the application or displays the callback error with a `diagnostic_id`. | Next |
| **14. Browser and Local:** If the callback error appears, copy its `diagnostic_id`. In **Local**, find `WorkOS callback failed` with the same ID. | The server diagnostic shows `stage=`, the exception type and message, and file/line locations. Known credentials and tokens are replaced with `[REDACTED]`. | Copy that diagnostic block. Do not copy the callback URL or the access-log line containing its authorization code. Next. If sign-in succeeds, go to step 16. |
| **15. Local (3):** Record the test failure. If the test is still waiting on the failed sign-in, press **Ctrl+C** and record that you interrupted it. | The final failure or interruption is visible. | Send the diagnostic block, matching ID, and Local (3) result. Stop this run. |
| **16. Local (3):** Let the test continue without manually submitting another report or closing its browser. | The test reports a pass or a failure. Successful sign-in alone does not establish that IT-66BR2S1 passed. | Record and send the final test result. |

This run gathers the underlying callback error. 
It does not assume that either saved API key is valid or revoked.
The launcher file is unchanged; step 7 supplies the session-key workaround for this run.
