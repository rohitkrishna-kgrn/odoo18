# CRM WhatsApp Leads (`crm_whatsapp_lead_gk`)

Creates one CRM lead for every message a customer sends to the company's
WhatsApp Business number (Meta WhatsApp Cloud API). Leads are listed under
**CRM > WhatsApp Leads**, next to Mail Leads.

## Install and upgrade

First installation, no service restart needed:

    /opt/odoo18/venv/bin/python3 /opt/odoo18/odoo/odoo-bin -c /etc/odoo18.conf -d live \
        -i crm_whatsapp_lead_gk --stop-after-init --http-port=8199 --gevent-port=8299 --workers=0

After changing the code: `systemctl restart odoo18`, then run the same command
with `-u` instead of `-i`. The result is in `/var/log/odoo18/odoo18.log`.

The module was called `crm_whatsapp_webhook_gk` before 18.0.1.3.0. Installing this one on
a database that has the old module takes over its leads, settings, token and access
rights. Delete the old folder afterwards; do not uninstall the old module first.

## Configure

1. In Meta for Developers, open the app, then *App settings > Basic*, and copy the **App secret**.
2. In Odoo, open **CRM > Configuration > WhatsApp Webhook Configuration**, paste it
   into **App Secret** and save.
3. In Meta, open *WhatsApp > Configuration*. Paste the **Webhook URL** as Callback URL and
   the **Access Token** as Verify token, then press *Verify and save*.
4. Under *Webhook fields*, subscribe to **messages**.
5. Send a WhatsApp message to the business number and open **CRM > WhatsApp Leads**.

## Who can do what

| Access | WhatsApp Leads | Configuration |
|---|---|---|
| CRM WhatsApp Leads: Administrator | all | yes |
| Sales: Administrator | only with CRM WhatsApp Leads: Administrator | yes |

Set it on the user form (*Settings > Users*), in the **CRM WhatsApp Leads** dropdown.

## Email and tag on WhatsApp leads

- Every WhatsApp lead gets the **WHATSAPP** tag.
- Email is optional while the lead has no salesperson and mandatory once it is assigned.

## How messages are authenticated

- **Verification (GET):** `hub.verify_token` must equal the Access Token.
- **Messages (POST):** Meta does not send the verify token with messages. It signs
  them with the App Secret (`X-Hub-Signature-256`), and that signature is checked.
- Other senders, such as a relay or a test tool, can pass the Access Token in an
  `X-Access-Token` or `Authorization: Bearer` header instead.

| Response | Meaning |
|---|---|
| 200 | Accepted, or nothing to do (status update, duplicate) |
| 400 | Not valid JSON, or not a WhatsApp notification |
| 403 | Wrong token or signature |
| 413 | Larger than 3 MB |
| 500 | A message could not be saved; Meta sends it again |
| 503 | Webhook switched off; Meta sends it again later |

The verify token is masked in the Odoo log. A reverse proxy keeps its own access
log, which records the verification URL including the token.

## Test with curl

    curl -i -X POST https://YOUR-DOMAIN/crm/whatsapp/webhook \
         -H 'Content-Type: application/json' -H 'X-Access-Token: YOUR-TOKEN' \
         --data @sample.json

## Reused from Mail Leads

- Field mapping: `crm.mail.lead._prepare_crm_lead_values()`
- *Assign To* popup: `crm.mail.lead.assign.wizard`, extended by inheritance
- Access levels, set up the same way, and menu placement

## Adding media download later

Images, documents, audio and video create a lead with the caption, file name and
media ID. `crm.lead._whatsapp_process_media()` is called for each of them and is the
place to download the file. That needs a Meta API access token.
