# Session record backup

This file decides how old session records are backed up, deleted, and restored. Records hold source code, tracker
content, and command output, so they leave this machine only encrypted.

## Rules

- Back up only the records the merged plan offers. The age threshold and the session checks of `SKILL.md` apply.
- The user types the passphrase once, in a hidden dialog of the first backup. The script saves it in the user's macOS
  keychain as `agent-session-record-backup` and uses it for every later check, backup, and restore on this Mac. Never ask
  for it, read it from the keychain, repeat it, or store it anywhere else yourself. When the user types it in the
  conversation, say that it is exposed and ask for a different one in the dialog.
- The saved passphrase guards the file in the cloud, not this Mac: a program that runs as the user can read it. To choose
  a new one, the user deletes that keychain item; an older image then asks for its own passphrase.
- Never store an account name, a token, or a cloud address in a file or a setting.
- Without macOS `hdiutil`, say that a backup is unavailable and leave the records where they are.

## Steps

1. Read the signed-in Google Drive account. When none is signed in, or the user wants another one, ask the user to sign in
   to Drive in Aside and run it again.

   ```text
   python3 scripts/local_data.py drive-account
   ```

2. Ask one question: name the offered record items with their number and size and that account, and ask which items to back
   up there and then delete. After the approval, run the next steps without asking again. For the first backup, add that a
   dialog asks for a new passphrase of at least 12 characters and once more to confirm it, and that a copy must be kept
   outside this Mac, such as in a password manager, because the backup is unreadable without it.
3. Create the image from the approved items only. The first backup waits for the dialog, so give the command a long timeout.
   When `passphrase_saved` is false, tell the user that later steps ask for the passphrase again.

   ```text
   python3 scripts/local_data.py backup --plan <plan.json> --select <id> [--select <id>]... --out <temporary folder>/backup
   ```

4. Upload with the approved account. The command stops when Drive is signed in to a different one. It sends the image in
   parts of 32 MiB, about 20 seconds each plus the transfer time, so run it in the background. After a failure, run it
   again; it sends only the missing parts.

   ```text
   python3 scripts/local_data.py drive-upload --image <image> --account <approved account>
   ```

5. Download the image again and verify that copy, never the local original:

   ```text
   python3 scripts/local_data.py drive-download --name <image file name> --out <temporary folder>/downloaded
   python3 scripts/local_data.py verify-backup --backup <backup.json> --downloaded <file>
   ```

6. When `verified` is false, report the reason and delete nothing. When it is true, run `delete` with
   `--backup <backup.json>` for the items approved in step 2. A record that changed after the backup stays and is listed as
   skipped.
7. Report the file name and the account the user must remember, the freed size, and every record left out or skipped.
   Then remove the two local copies of the image and `backup.json`, which are this session's own temporary files.

Without the `aside` command, or for another cloud service, ask the user to upload the image and download it again by hand,
and continue with `verify-backup`.

## Restore

```text
python3 scripts/local_data.py restore --image <file> (--all | --select <part of a record path>...)
```

- Fetch the image from Drive with `drive-download` first, or have the user download it. By hand, join the parts in the
  order of their names, such as `cat <image>.part* > <image>`.
- A record that already exists is never overwritten; it is listed as skipped with exit 1.
- A restored record counts as new, so the hosts and this skill do not treat it as old at once.
