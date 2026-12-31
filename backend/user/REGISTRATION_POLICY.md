# User Registration Policy

## Public Registration Status: DISABLED ❌

Public user registration is **disabled** in SoundWave. This is a security feature for multi-tenant deployments.

## User Creation

### First administrator

Compose startup creates a privileged account when `SW_PASSWORD` is set and the configured username is absent. That account must change its password at first login.

For a standalone installation without an administrator, run `python manage.py createsuperuser` in the configured backend environment and follow the prompts. This privileged command sets `is_admin`, `is_staff` and `is_superuser` to true.

### Ordinary accounts

Sign in as an administrator in SoundWave, open user management and select **Create User**. Enter account details and quotas, leave administrator access unchecked and save.

For automation, send an authenticated administrator request to `POST /api/user/admin/users/` with a JSON body like the following. Replace both password placeholders with the same unique password. The app validates password strength and confirmation.

```json
{
  "username": "newuser",
  "email": "user@example.com",
  "password": "<unique password>",
  "password_confirm": "<unique password>",
  "is_admin": false
}
```

A successful request returns HTTP 201. Staff status alone does not authorize account creation through this API.

### Optional Django administration

Django's separate `/admin/` interface is disabled by default (`DJANGO_ENABLE_ADMIN`). Leave it disabled for ordinary SoundWave provisioning. If explicitly enabled, Django staff access and permissions apply separately.

## Attempted Public Registration

If someone attempts to access the registration endpoint:

**Request**:
```bash
POST /api/user/register/
{
  "username": "newuser",
  "email": "user@example.com",
  "password": "password123"
}
```

**Response** (403 Forbidden):
```json
{
  "error": "Public registration is disabled",
  "message": "New users can only be created by administrators. Please contact your system administrator for account creation."
}
```

## Configuration

There is no setting that turns public registration on. The application has no sign-up
flow: `POST /api/user/register/` (and the same path under `/api/v1/`) always answers
403 with the message above, and accounts are created only by an administrator, as
described under "User Creation".

## Security Benefits

### Why Registration is Disabled

1. **Resource Control**: Admins control who gets accounts and resource quotas
2. **Quality Control**: Prevents spam accounts and abuse
3. **Multi-Tenancy**: Each user is a "tenant" with isolated data
4. **Storage Management**: Admins allocate storage based on needs
5. **Compliance**: Controlled user base for compliance requirements
6. **Billing**: Users can be tied to billing/subscription models

### Admin Capabilities

Admins have full control over:
- User creation and deletion
- Resource quotas (storage, channels, playlists)
- Account activation/deactivation
- 2FA reset
- Storage usage monitoring
- User permissions (admin/regular)

## User Onboarding Flow

### Recommended Process

1. **Request**: User requests account via email/form
2. **Admin Review**: Admin reviews request
3. **Account Creation**: Admin creates account with appropriate quotas
4. **Credentials**: Admin sends credentials to user securely
5. **First Login**: User logs in and changes password
6. **2FA Setup**: User sets up 2FA (recommended)

### Example Onboarding Email

```
Welcome to SoundWave!

Your account has been created:
- Username: john_doe
- Temporary Password: [generated_password]

Storage Quota: 50 GB
Max Channels: 50
Max Playlists: 100

Please login and change your password immediately:
http://soundwave.example.com/

For security, we recommend enabling 2FA in Settings.

Questions? Contact: admin@example.com
```

## API Endpoints

### Public Endpoints (No Auth Required)
- `POST /api/user/login/` - User login
- `POST /api/user/register/` - Returns 403 (disabled)

### Authenticated Endpoints
- `GET /api/user/account/` - Get current user
- `POST /api/user/logout/` - Logout
- `GET /api/user/config/` - User settings

### Admin-Only Endpoints
- `GET /api/user/admin/users/` - List all users
- `POST /api/user/admin/users/` - Create new user
- `PATCH /api/user/admin/users/{id}/` - Update user
- `POST /api/user/admin/users/{id}/reset_storage/` - Reset storage
- `POST /api/user/admin/users/{id}/toggle_active/` - Activate/deactivate

## Password Requirements

Passwords are checked by the validators listed in `AUTH_PASSWORD_VALIDATORS` in
`config/settings.py`, when an administrator creates an account and when a user
changes their password. A password is refused when it is:

- shorter than 8 characters,
- too similar to the account's username or email,
- a commonly used password,
- made of digits only.

There are no separate rules for upper case, lower case or special characters.

Whitespace is part of the password, including spaces at the beginning and end.
Enter the same characters when confirming a password, signing in or verifying
a profile change.

Upgrading leaves existing password hashes unchanged. Earlier versions removed
leading and trailing whitespace when administrators created accounts. For those
accounts, use the password without that whitespace until you change it. If you
set a password with leading or trailing spaces during first sign-in or in
Settings, enter those spaces exactly. Sign-in checks only the value you enter.

## Future Enhancements

Potential features for user management:

- [ ] Invitation system (admin sends invite links)
- [ ] Approval workflow (users request, admin approves)
- [ ] Self-service password reset
- [ ] Email verification
- [ ] Account expiration dates
- [ ] Welcome email templates
- [ ] User onboarding wizard
- [ ] Bulk user import from CSV
- [ ] SSO/LDAP integration
- [ ] OAuth providers (Google, GitHub)

## Troubleshooting

### "Registration is disabled" error

**Cause**: Public registration is intentionally disabled.

**Solution**: Contact system administrator to create an account.

### Cannot create users

**Cause**: User is not an admin.

**Solution**: Only admin users (`is_admin=True` or `is_superuser=True`) can create users.

See [First administrator](#first-administrator) for initial setup.

## Best Practices

1. **Strong Passwords**: Enforce strong password requirements
2. **Enable 2FA**: Require 2FA for admin accounts
3. **Audit Logs**: Track user creation and modifications
4. **Resource Planning**: Allocate quotas based on user needs
5. **Regular Review**: Periodically review active users
6. **Offboarding**: Deactivate accounts for departed users
7. **Backup**: Regular database backups including user data
8. **Documentation**: Keep user list and quotas documented
