# Another signed-in Aside account

An Aside account only selects a browser profile. The account that must be the user's own is the one signed in on the
target site, so judge identity there and never by the Aside account.

1. Run `aside account list`. When another account is signed in, rerun with `--account <id>` for that account. Do not
   ask the user which Aside account to use.
2. When the target site needs a login, let the first call to that site only read the user ID or email address the site
   is signed in as. Make every other call in a later command, after you have compared that identity with the user's own
   account on the site.
3. When the site is signed in as someone else, or you cannot confirm whose account it is, make no further call to the
   site under that Aside account. Repeat step 2 with the next signed-in account.
4. When no signed-in account is left, stop. Report each Aside account you tried and who the site was signed in as.
5. When every Aside account is signed out, say so and ask the user to sign in in Aside.
