# Backing up and restoring SoundWave

There are two kinds of backup, and they protect against different things.

| | Settings > Backup (JSON) | `scripts/backup-instance.sh` |
|---|---|---|
| Scope | One account's library definition | The whole instance |
| Audio files | No: tracks are downloaded again from their video IDs | Yes |
| Deleted or private videos | **Lost**: they cannot be downloaded again | Kept |
| Lyrics you supplied | No | Yes |
| Listening history, stats and achievements | No | Yes |
| Accounts, passwords and two-factor | No | Yes |
| Use it for | Moving a library to another account | Disaster recovery and upgrades |

Files imported in the browser ("Local Files") live only in that browser and are in neither backup.

## Moving one account with Settings > Backup

**Create backup** saves one UTF-8 JSON file. Keep it private. It contains the track definitions, favorites and ratings, ordered playlist memberships, custom smart playlists and their rules, channels and preferences. The destination manages its own built-in smart playlists. See the table above for the other exclusions.

| Inclusive limit | Standard v1 | Multipart v2 or v1 recovery |
|---|---:|---:|
| File size | 5 MiB | 20 MiB |
| Tracks | 5,000 | 10,000 |
| Playlists | 500 | 1,000 |
| Memberships across all playlists | 20,000 | 40,000 |
| Custom smart playlists | 200 | 400 |
| Rules per smart playlist | 50 | 100 |
| Channels | 1,000 | 2,000 |

SoundWave switches to v2 automatically when a v1 limit is exceeded. A v2 file holds up to 32 numbered parts, each at most 5 MiB including its JSON wrapper. A playlist and its items or rules stay together. The writer refuses a record that cannot fit or a rule that would change during restore. The reader checks the file's SHA-256 checksum, part sequence, identifiers and references before importing. Keep the parts in the original file.

### Recovering an older account file

1. Keep the original unchanged. Sign in to the destination account on the updated release. Choose **Settings > Backup > Restore from file** and select a copy of the entire JSON file. The preview automatically checks whether an older v1 file needs the higher recovery limits. No records are written during preview.
2. Review the counts, warnings and number of downloads. For an exact transfer, use an empty account. Existing playlists keep the positions of existing tracks, and matching smart playlist names keep the destination's rules. Settings from the file can replace the destination's preferences. Choose **Apply restore** only after reviewing these effects.
3. Verify the track counts, playlist order, rules and preferences in the destination. Keep the original until a new export succeeds. A recovered legacy file can still have an individual record larger than a v2 part or too little room for the v2 manifest.
4. If an indented **v1** file exceeds 20 MiB, try compacting a separate copy with an offline JSON tool that preserves strings, numbers and array order. If the data still exceeds a limit, keep the source and original file. Use a full instance backup for the original installation if available. Do not cut a JSON file into fragments, drop rules or upload it to an online converter. Files with missing parts need an intact copy or a new export.

## What the full backup contains

- `database.dump`: the PostgreSQL database.
- `files.tar`: the `audio` and `data` folders, including avatars.
- `MANIFEST.sha256` lists the path and SHA-256 checksum of every regular file in both trees. An empty list is valid only when both trees contain no files.
- `ARCHIVES.sha256` covers the dump, tar archive and manifest. For older backups without a format number it covers the dump and tar only. Restore always checks the complete file inventory against the extracted bytes.
- `VERSION` records the backup format, app version, image and PostgreSQL version.
- `secrets/`: only with `--include-secrets`.

**Left out on purpose:**

- **Redis.** It only holds the task queue and caches. After a restore, downloads still marked as pending are queued again by the regular schedule, and the job claims make a repeated task harmless, so replaying an old queue would add risk and no value.
- **`cache/`.** It holds export scratch files and can be rebuilt.

## Secrets

Secrets are only copied if you pass `--include-secrets`, and then the backup is as sensitive as they are. Without that flag, keep these yourself:

- `DJANGO_SECRET_KEY`, and `TOTP_ENC_KEY` if you set it. **Two-factor secrets are encrypted with one of these. Restore with a different key and those accounts cannot pass two-factor.**
- `POSTGRES_PASSWORD` and `REDIS_PASSWORD`. A restored instance can have new ones.
- `cookies.txt`. A fresh export works too.

## Making a backup

```bash
scripts/backup-instance.sh -f docker-compose.prod.yml --output /path/to/safe/place
```

Keep `scripts/instance_files.py` alongside both scripts. Use a backup directory outside the mounted folders. SoundWave stops while the backup runs and starts again afterwards even if the backup fails. Keep other writers off the database and mounts. A complete backup includes `ARCHIVES.sha256`. Copy it all off the machine and keep it private.

The scripts support regular files and directories. New backups store each hard-linked name as a separate file. Move symlinks and special files out of the source trees before backup. Restore refuses archives with link entries, including older tar hard links.

## Restoring

Use a **separate, offline destination** with its own PostgreSQL storage and mounts. Leave the previous installation available for rollback. The supplied Compose files use fixed container names, so use a separate host if those names are already in use. Restore never stops a running application. Keep the destination app, workers, other writers and automatic restarts off until verification finishes.

1. Use a trusted backup and check the recorded versions in `VERSION`. Checksums detect damage but cannot authenticate a backup. Configure `.env` with the **same `DJANGO_SECRET_KEY` and, if set, `TOTP_ENC_KEY`**. Put `cookies.txt` in place.
2. Move any previous destination folders aside intact, including hidden entries. Run `./setup-dirs.sh` to create `audio`, `cache` and `data` owned by UID 1000. It does not empty them. Even a lone `.gitignore` or an empty subdirectory in `audio` or `data` blocks restore. A fresh checkout no longer puts a marker there.
3. Use a fresh, empty PostgreSQL database with its normal `public` schema. The configured role must own the database and be able to create and rename databases. Allow space for the restored database and unpacked files. Use Linux mounts that support exclusive renames. Run the restore from the repository root.

   ```bash
   scripts/restore-instance.sh -f docker-compose.prod.yml /path/to/soundwave-YYYYMMDD-HHMMSS
   ```

4. The script verifies the checksums, stages files inside each mount and compares their full inventory **before import**. It starts only PostgreSQL and imports into a temporary database. With the app offline it moves the files into place without overwriting, verifies them again and switches the two database names in one transaction. It prints the retained empty database name (`sw_restore_…_previous`).
5. After success, run `docker compose -f docker-compose.prod.yml up -d`, then `scripts/check-readiness.sh -f docker-compose.prod.yml`. Check accounts, library counts, avatars and playback before directing traffic to this instance.

SoundWave applies any newer database migrations when it starts, so restoring an older backup into a newer image is supported.

### If the restore fails

On ordinary failures before the database switch, the script withdraws its own files and drops its temporary database. Correct the cause and verify that the destination is empty before retrying. The database transaction cannot cover the two filesystem mounts. After an interruption, a lost confirmation or a cleanup warning, keep the destination offline. Inspect the database names, both `.sw_restore_*` directories and their move records. If the switch committed, preserve the matching files and database together. If ownership or the outcome is unclear, keep that destination intact and retry on a new empty instance.

## Upgrading and going back

Database migrations only move forward, so **an older image cannot run against a database a newer image has already migrated.**

1. Before upgrading, run `scripts/backup-instance.sh`. Its `VERSION` file records the image you are on.
2. Pin to a version you can return to, using an image tag such as `ghcr.io/aiulian25/soundwave:1.20.2` rather than `main`. The digest of every published image is in that release's workflow summary.
3. Upgrade: `docker compose -f docker-compose.prod.yml pull`, then `up -d`.

**Channel queue upgrade (`download.0005_queue_channel_source`)** — Keep old workers and unsubscribe requests stopped during the switch. The bundled image applies the nullable column and index at startup before launching the sync worker, download worker and web server. If starting components separately, apply the migration first, switch all queue writers to the new version, then enable the new readers for cancellation, counts and quality. An old reader can still cancel unrelated jobs by name.

The migration assigns a channel only to unfinished work matching a single subscription and the old sync job format. Ambiguous jobs and jobs added by older writers after migration keep a null source. They remain in the queue, use account quality and survive channel removal. To review them, look for unfinished rows in `download_downloadqueue` with `source_channel_id IS NULL` and a nonempty `channel_name`. Manual and restored jobs can also match this filter. A display name alone cannot establish which subscription requested a download.

To go back after an upgrade has migrated the database, restore the backup from step 1 onto an empty instance with the old image. Anything changed since that backup is lost. Changing the image tag alone is not enough.

Elasticsearch is no longer used. An old `es_data` volume can stay or go as you prefer, and nothing needs rebuilding.

Releases before v1.21.0 shipped a default Elasticsearch password in the Compose files, and it remains in the repository's public history. If you ever reused that password for anything else, change it there.

## One-time transfer from SQLite to PostgreSQL

**Retire old copies of `scripts/migrate_sqlite_to_pg.py`.** They can clear existing tables before an error stops the transfer. Use the current helper only with a new, dedicated PostgreSQL staging database. Keep the original database, files and encryption keys available for rollback.

1. Stop writes and make a consistent SQLite backup including any pending WAL data. Work on a separate copy. Both databases must match the same SoundWave release, including the migration history, tables, keys and standard Django content types and permissions. If the source needs an upgrade, upgrade and verify a copy first. Never edit migration records or remove data to pass a check.
2. In an isolated SoundWave environment, point `DATABASE_URL` or `POSTGRES_*` at the new database and verify the destination. Use the role that owns the schema and sequences. Bypass the normal entrypoint so it cannot create an admin or start workers. Run `python /app/backend/manage.py migrate --noinput` on staging **before** mounting the source copy.
3. Place the closed snapshot at `/app/data/db.sqlite3` and the matching helper at `/app/data/migrate_sqlite_to_pg.py` in a private staging directory. Run `python /app/data/migrate_sqlite_to_pg.py` with the same PostgreSQL settings. The helper reads SQLite in read-only mode and rejects extra tables, existing application rows or a conflicting writer. It commits all imported rows and sequence changes together.
4. On error, keep traffic off staging and investigate before retrying on a fresh database. On success, compare the reported totals with SQLite, check account permissions and playlist membership, and verify a new record can be created on a test copy. Transfer media and other files separately. Switch traffic only after verification. The helper never switches databases for the running application.

## After a restore, on a phone or laptop

Offline downloads and locally imported files live in each browser. They are not touched by a server restore, and offline status is re-checked against what is really on that device.
