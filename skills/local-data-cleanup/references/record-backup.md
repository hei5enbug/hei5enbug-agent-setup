# Session record backup

This file decides how old session records are backed up, deleted, and restored. Records hold source code, tracker
content, and command output, so they leave this machine only encrypted.

## Rules

- Back up only the records the merged plan offers. The age threshold and the session checks of `SKILL.md` apply.
- Never ask for, read, repeat, or store the passphrase. The script shows a dialog with a hidden field on the user's screen
  and passes the answer to `hdiutil` through a pipe. When the user types it in the conversation, say that it is exposed
  and ask for a different one in the dialog.
- Never store an account name, a token, or a cloud address in a file or a setting.
- Without macOS `hdiutil`, say that a backup is unavailable and leave the records where they are.

## Steps

1. Tell the user the number and size of the records, that a dialog will ask twice for a passphrase of at least 12
   characters, and that a lost passphrase
   makes the backup unreadable. Suggest keeping the passphrase in a password manager, not only on this Mac.
2. Create the image. The command waits for the dialog, so give it a long timeout.

   ```text
   python3 scripts/local_data.py backup --plan <plan.json> --out <temporary folder>/backup
   ```

3. On every run, ask the user to sign in to the cloud storage account they want to use, even when the browser is already
   signed in to one. Read the signed-in account on the page and show it.
4. Name the file, its size, and that account in one line, and upload after the user approves. Use the host's browser
   route when it can choose a file; otherwise ask the user to drop the file on the page.
5. Download the uploaded file again into a new folder and verify that copy, never the local original. The dialog asks
   for the passphrase once more:

   ```text
   python3 scripts/local_data.py verify-backup --backup <backup.json> --downloaded <file>
   ```

6. When `verified` is false, report the reason and delete nothing. When it is true, ask which record items to delete and
   run `delete` with `--backup <backup.json>`. A record that changed after the backup stays and is listed as skipped.
7. Report the file name and the account the user must remember, the freed size, and every record left out or skipped.
   Then remove the two local copies of the image and `backup.json`, which are this session's own temporary files.

## Restore

```text
python3 scripts/local_data.py restore --image <file> (--all | --select <part of a record path>...)
```

- The user downloads the image from their account first.
- A record that already exists is never overwritten; it is listed as skipped with exit 1.
- A restored record counts as new, so the hosts and this skill do not treat it as old at once.
