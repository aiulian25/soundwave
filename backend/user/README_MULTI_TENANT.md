# Multi-Tenant Admin System - Implementation Guide

## Overview

This system transforms SoundWave into a multi-tenant platform where:
- **Admins** can manage all users and their content
- **Users** have isolated channels, playlists, and audio files
- Each user operates as if they have their own Docker container
- Resource limits (storage, channels, playlists) are enforced per user

## Architecture

### User Isolation Model

```
Admin User (is_admin=True)
├── Can create/manage all users
├── Access all content across users
└── Set resource quotas

Regular User
├── Own channels (subscriptions)
├── Own playlists
├── Own audio files
└── Cannot see other users' data
```

### Database Schema Changes

**Account Model** (`user/models.py`):
```python
- storage_quota_gb: int (default 50 GB)
- storage_used_gb: float (tracked automatically)
- max_channels: int (default 50)
- max_playlists: int (default 100)
- user_notes: text (admin notes)
- created_by: ForeignKey to admin who created user
```

**UserYouTubeAccount Model** (legacy):

The table is kept so existing records are not lost, but nothing uses it: it has no API, and
it no longer has anywhere to keep cookie text. Downloads use one cookies file for the whole
instance, which the operator supplies (see "YouTube Cookies" in the [main README](../../README.md)).

**Channel Model** (UPDATED):
```python
+ owner: ForeignKey to Account
+ youtube_account: ForeignKey to UserYouTubeAccount
+ auto_download: bool per channel
+ download_quality: choices per channel
```

**Audio Model** (UPDATED):
```python
+ owner: ForeignKey to Account
```

**Playlist Model** (UPDATED):
```python
+ owner: ForeignKey to Account
+ auto_download: bool per playlist
```

### Unique Constraints

- **Channel**: `(owner, channel_id)` - Each user can subscribe once per channel
- **Audio**: `(owner, youtube_id)` - Each user can have one copy of each video
- **Playlist**: `(owner, playlist_id)` - Each user can subscribe once per playlist

## Backend Implementation

### Storage accounting

No middleware tracks storage. The code that owns it:

- **What an account uses**: `Account.stored_bytes` and `Account.calculate_storage_usage`
  in `user/models.py`, which add up the account's stored files and save the total in
  `storage_used_gb`.
- **Uploads of local files**: the quota check in `audio/views_local.py` refuses an
  upload that would take the account over its quota.
- **Downloads**: in `audio/storage_service.py`, `DownloadBudget` estimates what a download
  will hold on disk and `reserve_download` reserves that space against the quota before
  the download starts.

> Isolation is **not** middleware-based either. It is enforced per view by
> `ApiBaseView.filter_owned` (`common/views.py`). A `request.filter_by_user()` helper
> once let admins bypass owner scoping; it was unused and was removed --
> use `filter_owned` instead.

### Permissions (`common/permissions.py`)

**IsOwnerOrAdmin**:
- Users can only access their own objects
- Admins can access everything

**CanManageUsers**:
- Only admins can manage users

**WithinQuotaLimits**:
- Checks storage/channel/playlist quotas
- Admins bypass quota checks

### Admin API (`user/views_admin.py`)

**UserManagementViewSet**:
```python
GET    /api/user/admin/users/              # List users
POST   /api/user/admin/users/              # Create user
GET    /api/user/admin/users/{id}/         # User details
PATCH  /api/user/admin/users/{id}/         # Update user
DELETE /api/user/admin/users/{id}/         # Delete account and clean up unshared media
DELETE /api/user/admin/users/{id}/delete_user/   # Same operation
GET    /api/user/admin/users/{id}/stats/   # User statistics
POST   /api/user/admin/users/{id}/reset_storage/   # recalculates displayed usage from the account's media; frees nothing
POST   /api/user/admin/users/{id}/reset_2fa/
POST   /api/user/admin/users/{id}/toggle_active/
GET    /api/user/admin/users/{id}/channels/
GET    /api/user/admin/users/{id}/playlists/
GET    /api/user/admin/users/system_stats/ # System-wide stats
```

There is no YouTube-accounts API. The earlier `/api/user/admin/youtube-accounts/` routes were
withdrawn and answer 404.

### Django Admin (`user/admin_users.py`)

Enhanced admin interface with:
- User list with storage/channel/playlist counts
- Visual storage progress bars
- Bulk actions (recalculate storage usage, enable or disable users, reset 2FA and remove passkeys)
- Legacy YouTube account records (kept, not used by downloads)
- Per-user notes

### Account changes in both interfaces

An active administrator or superuser must remain. Staff status alone does not count.
You cannot delete your own account. A suspended administrator can be deleted while
one active manager remains. If a selection would break these rules, the whole change
is refused. Suspension is reversible.

**Reset 2FA and remove passkeys** disables the authenticator app, invalidates all
backup codes and removes every passkey for each selected account, even when its
authenticator is already off. Review the names before confirming. Django admin
previously kept passkeys during a bulk reset. Ordinary edits leave these factors
alone. Earlier resets are not repeated.

On deletion, database changes commit before file removal. Shared media stays
available to surviving owners. The API's `files_deleted` counts removed tracks,
uploads and uploaded covers. If `file_errors` is present, the account was deleted
but cleanup was incomplete. Check the server logs before inspecting leftover
files. Do not retry the account deletion. No earlier deletions are revisited.

### Reconcile incomplete cleanup

1. Note the deletion time and account ID. In restricted server logs, find the matching account deletion and media or avatar cleanup warnings. Keep filenames private.
2. Pause storage writers and back up the database and files together. Resolve any storage permissions or availability errors before inspecting the affected files.
3. Check each candidate against all surviving owners. Compare media paths with `Audio.file_path`, `LocalAudio.file`, `LocalAudio.cover_art` and `LocalAudioPlaylist.cover_image`. Check avatar names and full references in `Account.avatar`. If a lookup failed, a path is ambiguous or any reference remains, keep the file.
4. Move only verified unreferenced files within managed storage to protected quarantine. Resume writers, confirm surviving accounts can still access their media and restore any needed file before clearing quarantine according to your retention policy.

## Frontend Implementation

### AdminUsersPage Component

**Features**:
- System statistics dashboard (users, content, storage)
- Users table with status, storage, content counts
- Create user dialog with full settings
- Edit user dialog with quota management
- User details modal with comprehensive info
- Quick actions (activate/deactivate, recalculate storage usage, reset 2FA)

**UI Components**:
```tsx
- System stats cards (users, content, storage)
- Users table (sortable, filterable)
- Create user form (username, email, password, quotas)
- Edit user form (quotas, status, permissions)
- User details modal (all stats and metadata)
- Actions menu (edit, toggle, reset)
```

## Migration Strategy

### Step 1: Apply Migrations

Installing or upgrading needs no migration command: the container applies the committed
migrations when it starts (`docker_assets/run.sh`). Follow the [main README](../../README.md)
for installation. Do not run `makemigrations` on an installed instance; it would create
schema changes that exist only on that machine.

Only a contributor who changes a model creates a migration, and commits it with the change:

```bash
python manage.py makemigrations
python manage.py migrate
```

### Step 2: Data Migration

For existing data, create a data migration to set owner fields:

```python
# Create empty migration
python manage.py makemigrations --empty user --name set_default_owner

# Edit migration file
def set_default_owner(apps, schema_editor):
    Account = apps.get_model('user', 'Account')
    Channel = apps.get_model('channel', 'Channel')
    Audio = apps.get_model('audio', 'Audio')
    Playlist = apps.get_model('playlist', 'Playlist')
    
    # Get or create default admin user
    admin = Account.objects.filter(is_superuser=True).first()
    if not admin:
        admin = Account.objects.create_superuser(
            username='admin',
            email='admin@example.com',
            password='changeme'
        )
    
    # Assign owner to existing records
    Channel.objects.filter(owner__isnull=True).update(owner=admin)
    Audio.objects.filter(owner__isnull=True).update(owner=admin)
    Playlist.objects.filter(owner__isnull=True).update(owner=admin)
```

### Step 3: Update Views

Update existing views to use owner filtering:

```python
# Before
Audio.objects.all()

# After
Audio.objects.filter(owner=request.user)
# or, inside an ApiBaseView subclass:
self.filter_owned(Audio.objects.all())
```

### Step 4: Update Serializers

Ensure owner is set on create:

```python
def perform_create(self, serializer):
    serializer.save(owner=self.request.user)
```

## Usage Examples

### Admin Creating User

```bash
POST /api/user/admin/users/
{
  "username": "john_doe",
  "email": "john@example.com",
  "password": "secure123",
  "password_confirm": "secure123",
  "storage_quota_gb": 100,
  "max_channels": 75,
  "max_playlists": 150,
  "is_admin": false,
  "is_active": true,
  "user_notes": "Premium user - increased quotas"
}
```

### User Subscribing to Channel

```bash
POST /api/channel/
{
  "url": "https://www.youtube.com/@channel"
}
```

## Resource Quota Enforcement

### Storage Quota

```python
# Checked before download
if user.storage_used_gb >= user.storage_quota_gb:
    raise PermissionDenied("Storage quota exceeded")

# Updated after download
file_size_gb = file_size_bytes / (1024**3)
user.storage_used_gb += file_size_gb
user.save()

# Updated after deletion
user.storage_used_gb -= file_size_gb
user.save()
```

### Channel Limit

```python
# Checked before subscribing
if not user.can_add_channel:
    raise PermissionDenied(f"Channel limit reached ({user.max_channels})")

# Property in Account model
@property
def can_add_channel(self):
    current_count = self.channels.count()
    return current_count < self.max_channels
```

### Playlist Limit

```python
# Checked before creating
if not user.can_add_playlist:
    raise PermissionDenied(f"Playlist limit reached ({user.max_playlists})")

# Property in Account model
@property
def can_add_playlist(self):
    current_count = self.playlists.count()
    return current_count < self.max_playlists
```

## Security Considerations

### Data Isolation

1. **Queryset Filtering**: All queries are filtered by owner
2. **Views**: `ApiBaseView.filter_owned` scopes strictly by owner -- including admins
3. **Permissions**: IsOwnerOrAdmin checks object-level permissions
4. **Cross-tenant access**: an endpoint that must span tenants has to opt in explicitly
   with `filter_owned(..., allow_admin_all=True)`

### Authentication

1. **User Authentication**: Standard Django auth with 2FA support
2. **YouTube Authentication**: one cookies file for the whole instance, supplied by the operator; nothing is stored per user
3. **API Authentication**: Token-based with user context

### File Storage

User files should be stored in isolated directories:

```python
# File path structure
/media/
  └── users/
      ├── user_1/
      │   ├── audio/
      │   └── thumbnails/
      ├── user_2/
      │   ├── audio/
      │   └── thumbnails/
      └── ...
```

## Celery Tasks

Update tasks to respect user isolation:

```python
@shared_task
def download_audio(audio_id, user_id):
    audio = Audio.objects.get(id=audio_id, owner_id=user_id)
    user = audio.owner
    
    # Download to user's directory
    output_path = f'/media/users/user_{user_id}/audio/'
    
    # Check quota before download
    if user.storage_used_gb >= user.storage_quota_gb:
        raise Exception("Storage quota exceeded")
    
    # Download...
    
    # Update storage
    user.storage_used_gb += file_size_gb
    user.save()
```

## Testing

### Test User Isolation

```python
def test_user_cannot_access_other_user_data():
    user1 = Account.objects.create_user('user1', 'user1@test.com', 'pass')
    user2 = Account.objects.create_user('user2', 'user2@test.com', 'pass')
    
    audio1 = Audio.objects.create(owner=user1, youtube_id='xxx')
    audio2 = Audio.objects.create(owner=user2, youtube_id='yyy')
    
    # User1 should only see their audio
    assert Audio.objects.filter(owner=user1).count() == 1
    assert Audio.objects.filter(owner=user2).count() == 1
```

### Test Quota Enforcement

```python
def test_storage_quota_enforced():
    user = Account.objects.create_user(
        'user', 'user@test.com', 'pass',
        storage_quota_gb=10,
        storage_used_gb=10
    )
    
    # Should fail when quota exceeded
    with pytest.raises(PermissionDenied):
        download_audio(audio_id, user.id)
```

## Performance Optimization

### Database Indexes

```python
class Meta:
    indexes = [
        models.Index(fields=['owner', 'youtube_id']),
        models.Index(fields=['owner', 'channel_id']),
        models.Index(fields=['owner', '-published_date']),
    ]
```

### Query Optimization

```python
# Use select_related for foreign keys
Audio.objects.filter(owner=user).select_related('owner')

# Use prefetch_related for reverse relations
User.objects.prefetch_related('channels', 'playlists', 'audio_files')
```

### Caching

```python
# Cache user stats
cache_key = f'user_stats_{user.id}'
stats = cache.get(cache_key)
if not stats:
    stats = calculate_user_stats(user)
    cache.set(cache_key, stats, 300)  # 5 minutes
```

## Future Enhancements

- [ ] User groups and team accounts
- [ ] Shared playlists between users
- [ ] Storage pooling for organizations
- [ ] Usage analytics per user
- [ ] API rate limiting per user
- [ ] Custom branding per user
- [ ] Billing and subscription management
- [ ] OAuth integration for YouTube
- [ ] Automated quota adjustment based on usage
- [ ] User data export/import
