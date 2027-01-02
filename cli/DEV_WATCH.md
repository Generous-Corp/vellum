# Rebuild when a project changes

Run this bounded check from the project directory with a compatible macOS SDK.

```sh
vellum dev --target macos --test-mode --max-reloads 1 --timeout 30
```

After the initial build, edit the entry and save. A content change, atomic
replacement with different bytes, or deletion can trigger a rebuild. A change
to the project lock requires restarting the command.

The web and macOS backends stage each build separately. Competing publishers
serialize the source check, ownership check and replacement. A changed build
parent stops publication. Native component builds use a private ABI header
in their own staging directory. Move a modified,
restored or older unverified output out of the build directory before rebuilding.
Receipts and digests must be small regular files. Build parents and owned
trees cannot contain links or Windows directory reparse points such as
junctions. On macOS and Linux directory exchange requires filesystem support.

Windows web replacement briefly moves the verified output to the sibling
`.web.previous` before renaming the new tree into place. If the second rename
fails, the publisher tries to restore the old output. If interrupted in the
gap, the next build checks the receipt and restores the old tree before
bundling. When both names exist it verifies both before retiring the backup.
Move aside unverified trees for inspection.

Scratch stays private. Published output uses the normal directory permissions
under the caller's umask. After replacement and cleanup, the builder checks
that the public path still names the new output. A missing or replaced output
fails the build. A retirement warning alone leaves the new output public.
Check the reported directory for retained files. Cleanup removes only verified entries. A late addition stays
in the retired directory. Failed builds without a receipt can leave nonempty
staging directories. On macOS and Linux an interruption may leave private
staging and ownership files. Automatic name recovery applies only to the
Windows rename gap.

Test mode uses a verification adapter without a window. The native adapter
still restarts the app. The timeout is checked between operations, so a
running backend build can extend past it.
