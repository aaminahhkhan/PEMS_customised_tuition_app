# Parent Portal: safe release check

The patch does not change the Flask signing key, cookie name or lifetime, session format,
passwords for existing users, or the database schema. Deploy only with the same stable
session and Web Push signing keys and the same origin. A new hostname cannot reuse a
production cookie or push registration. Do not import production cookies or copy real
parent data to staging. Do not send production test alerts.

## Run locally with test data

- Install Python dependencies from `requirements.txt`, then run `python -m unittest`.
- Run `node --test test_offline_queue.js`.
- With Playwright and Chromium available, run `node test_parent_portal_browser.js`.
  Set `PEMS_CHROMIUM_EXECUTABLE` only if using an already-installed Chromium binary.
  It uses a loopback fixture server, synthetic accounts, and an injected browser push.
- Rebuild the local parent stylesheet after template class changes:
  `sh scripts/build-parent-css.sh`.

## On a staging phone, before merging or deploying

1. Prepare separate test family and staff accounts. Sign in as the parent on a
   pre-change staging build. Deploy the candidate on that **same staging origin**
   without rotating keys. Reopen the browser and installed app. Neither should
   ask that already-signed-in parent for credentials again.
2. On Android Chrome, open the parent portal, enable phone alerts, and install it.
   Reopen from the icon and confirm the setup status is correct and no permission
   dialog repeats. On iPhone, add the app to the Home Screen first and open it from
   there before turning on alerts. Test both Allow and Block/Maybe later.
3. Use **Send test alert**. Close the app, lock the phone, then use staging to
   publish a test notice to the test family. Confirm it appears in the phone’s
   notification tray, not just in PEMS. Tap the phone alert and confirm it
   opens the parent inbox. Repeat with temporary loss of connectivity.
4. Check that a billing outage still lets a parent see attendance and notices,
   and does not display payable amounts or online transfer instructions. On
   recovery, check month, amount, and configured payment account. Never use a
   real payment.
5. If a phone receives inbox updates but no OS alert, check its Home Screen app
   context, browser and OS alert permission, Do Not Disturb, and whether its
   subscription is associated with the test family. A push provider accepting a
   message is not a delivery receipt from the device.

The existing dispatcher remains in-process. The candidate retries a limited
set of transient provider rejections once; it is not a durable delivery queue
and cannot guarantee timely display on every phone.
