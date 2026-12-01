---
name: send-mail
description: Prepare, preview, and send user-approved plain-text email through a configured Himalaya account. Supports one primary recipient per message, optional CC and BCC recipients, and file attachments.
---

# Send mail

Use the Python helper beside this SKILL.md. The Codex and Claude installers offer this skill after ingest-mail. The account needs Himalaya with `message compose --attach` and `message send` support (verified with 2.1.0), including a configured outbound route. If the sender is unclear, use `himalaya account list` and resolve which account the user intends.

## Prepare and review

Write the body as a private UTF-8 file. Run the following from the skill directory, using actual paths for the body and attachments. Repeat each CC, BCC, or attachment flag once per item. A message can omit all three.

```bash
python3 send_mail.py prepare --account sales --to buyer@example.com \
  --cc advisor@example.com --subject 'Requested floor plan' \
  --body-file '/path/to/body.txt' --attach '/path/to/Floor Plan.pdf' --json
```

Show the actual sender, To, CC, BCC, subject, body including any signature, and attachment filenames and sizes from the returned preview. Retain the returned draft ID. If the user requests edits, prepare a new draft and use its ID for approval. A draft records the exact composed message, including attachment bytes.

BCC addresses stay in the draft's `Bcc:` header, and Himalaya reads them from there as envelope recipients when sending. Confirm the BCC recipients with the user before sending, and never copy them into the body or the To/CC lines.

## Submit the approved draft

After approval for those recipients and contents, invoke the helper with the approved ID:

```bash
python3 send_mail.py send --draft DRAFT_ID --confirm
```

Report acceptance by Himalaya. A repeated call for an accepted ID reads the local receipt. If the helper reports an unknown outcome, stop and reconcile with the sending account before any new attempt. A fresh draft bypasses the original ID's duplicate protection.

For an externally prepared recipient list, the caller owns spreadsheet reading, list storage, and iteration. Prepare one draft per primary recipient. Compare body, subject, sender, CCs, and attachment hashes across drafts. Show the exact recipient list for approval and explain that shared CCs receive one copy per primary recipient. One approval covers the displayed set. Track outcomes by recipient and draft ID, and pause on an uncertain submission.

Drafts live under `$XDG_STATE_HOME/llm-wiki/send-mail/drafts`, defaulting to `~/.local/state/llm-wiki/send-mail/drafts`. Successful submission leaves a local acceptance receipt and removes the message payload. The helper reads account credentials through Himalaya and requires no wiki or raw-source writes.
