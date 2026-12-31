"""User API views"""

import logging
import os
import mimetypes
import re
import secrets
from copy import copy
from pathlib import Path
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponse, FileResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser, FormParser
from common.expiring_token import is_token_expired
from common.permissions import NotFromAnotherSite
from common.views import ApiBaseView
from common.rate_limiter import get_client_ip
from user.models import Account, APIKey
from user.serializers import (
    AccountSerializer,
    ProfileSerializer,
    LoginSerializer,
    UserConfigSerializer,
    TwoFactorSetupSerializer,
    TwoFactorSetupRequestSerializer,
    TwoFactorVerifySerializer,
    TwoFactorProofSerializer,
    TwoFactorStatusSerializer,
    APIKeySerializer,
    APIKeyCreateSerializer,
    APIKeyCreatedSerializer,
)
from user.two_factor import (
    generate_totp_secret,
    get_totp_uri,
    generate_qr_code,
    verify_account_totp,
    generate_backup_codes,
    encrypt_secret,
    hash_backup_codes,
    verify_and_consume_backup_code,
)
from datetime import datetime
from django.conf import settings

# Avatar storage location. Derives from DATA_DIR so it is writable in every
# environment (prod default DATA_DIR=/app/data → /app/data/avatars, unchanged).
AVATAR_DIR = Path(getattr(settings, 'DATA_DIR', '/app/data')) / 'avatars'
PRESET_AVATAR_PREFIX = 'preset_'
# Random part of an uploaded avatar's name, so two uploads in the same second never share a file.
AVATAR_NAME_RANDOM_BYTES = 8
# Also counts wrong passwords given to set up 2FA, so neither offers extra guesses at the password.
CHANGE_PASSWORD_ACTION = 'change_password'

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = Account._meta.get_field('username').max_length
# The profile form's own rule. ASCII only: str.isalnum() also accepts other scripts' letters.
USERNAME_CHARACTERS = re.compile(r'[A-Za-z0-9_]+')

audit_log = logging.getLogger('security.audit')
logger = logging.getLogger(__name__)


def custom_avatar_file(avatar_value, avatar_dir):
    """The file a stored avatar value names, or None for no avatar or a preset."""
    if not avatar_value or avatar_value.startswith(PRESET_AVATAR_PREFIX):
        return None
    return avatar_dir / avatar_value.split('/')[-1]


def username_refusal(username):
    """Why a newly chosen username is not acceptable, or None when it is."""
    if len(username) < USERNAME_MIN_LENGTH:
        return f'Username must be at least {USERNAME_MIN_LENGTH} characters long'
    if len(username) > USERNAME_MAX_LENGTH:
        return f'Username must be at most {USERNAME_MAX_LENGTH} characters long'
    if not USERNAME_CHARACTERS.fullmatch(username):
        return 'Username can only contain letters, numbers, and underscores'
    return None


def remove_avatar_file(path):
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.warning('Could not delete avatar %s: %s', path.name, error.strerror)


def _write_avatar_durably(path, data):
    """The whole image is on disk before anything points at it; a failed write leaves nothing."""
    with open(path, 'xb') as destination:
        try:
            destination.write(data)
            destination.flush()
            os.fsync(destination.fileno())
        except OSError:
            path.unlink(missing_ok=True)
            raise


def _point_avatar_at(user, avatar_value, avatar_dir):
    """Save the account's avatar; the custom image it replaces is removed only once that commits.

    The row lock makes concurrent changes take turns, so each one removes the image the
    previous one saved and none is left missing or orphaned.
    """
    with transaction.atomic():
        account = Account.objects.select_for_update().get(pk=user.pk)
        replaced_file = custom_avatar_file(account.avatar, avatar_dir)
        account.avatar = avatar_value
        account.save(update_fields=['avatar'])
        if replaced_file is not None and replaced_file != custom_avatar_file(avatar_value, avatar_dir):
            transaction.on_commit(lambda: remove_avatar_file(replaced_file))
    user.avatar = avatar_value


@method_decorator(ensure_csrf_cookie, name='dispatch')
class CsrfTokenView(APIView):
    """Issue a CSRF cookie for SPA clients before unsafe requests."""
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({'detail': 'CSRF cookie set'})


class UserAccountView(ApiBaseView):
    """User account endpoint"""

    def get(self, request):
        """Get current user account"""
        user = request.user
        # Calculate current storage usage
        user.calculate_storage_usage()
        serializer = ProfileSerializer(user)
        return Response(serializer.data)


class UserProfileView(ApiBaseView):
    """User profile management with brute-force protection"""

    @staticmethod
    def _email_send_failed(user):
        user.refresh_from_db()
        return Response(
            {'error': 'Could not send the confirmation email. Please try again later.',
             'code': 'email_send_failed', 'user': ProfileSerializer(user).data},
            status=status.HTTP_502_BAD_GATEWAY
        )
    
    def patch(self, request):
        """Update user profile (username, email, first_name, last_name)"""
        from common.rate_limiter import (
            is_sensitive_action_locked,
            record_sensitive_action_failure,
            clear_sensitive_action_attempts,
            SENSITIVE_ACTION_MAX_ATTEMPTS,
        )
        
        user = request.user
        action_type = 'profile_update'
        
        username = request.data.get('username')
        email = request.data.get('email')
        first_name = request.data.get('first_name')
        last_name = request.data.get('last_name')
        current_password = request.data.get('current_password', '')
        if not isinstance(current_password, str):
            return Response(
                {'error': 'Current password must be a string'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # At least one field must be provided
        if not username and not email and first_name is None and last_name is None:
            return Response(
                {'error': 'At least one field (username, email, first_name, last_name) must be provided'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Password is required to change username or email (security critical fields)
        if (username or email) and not current_password:
            return Response(
                {'error': 'Current password is required to change username or email'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Check lockout only if password verification is needed
        if current_password:
            locked, remaining_seconds = is_sensitive_action_locked(user.id, action_type)
            if locked:
                return Response(
                    {
                        'error': 'Too many failed attempts. Please try again later.',
                        'locked': True,
                        'remaining_seconds': remaining_seconds,
                    },
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
        
        # Verify current password only if it's provided (for username/email changes)
        if current_password and not user.check_password(current_password):
            attempts, is_now_locked, lockout_duration = record_sensitive_action_failure(user.id, action_type)
            
            if is_now_locked:
                return Response(
                    {
                        'error': f'Too many failed attempts. Locked for {lockout_duration // 60} minutes.',
                        'locked': True,
                        'remaining_seconds': lockout_duration,
                    },
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            
            remaining = SENSITIVE_ACTION_MAX_ATTEMPTS - attempts
            return Response(
                {
                    'error': 'Current password is incorrect',
                    'remaining_attempts': remaining,
                },
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        # Reject the whole edit before either delivery or persistence.
        for field in ('username', 'email', 'first_name', 'last_name'):
            if field not in request.data:
                continue
            value = request.data[field]
            limit = Account._meta.get_field(field).max_length
            if not isinstance(value, str) or len(value) > limit or '\x00' in value:
                return Response({'error': f'{field} must be a string of at most {limit} characters'},
                                status=status.HTTP_400_BAD_REQUEST)

        if 'email' in request.data and email != user.email:
            try:
                validate_email(email)
            except ValidationError:
                return Response({'error': 'Invalid email address'}, status=status.HTTP_400_BAD_REQUEST)

        # Validate username
        if 'username' in request.data and username != user.username:
            username = username.strip()
            # The current name sent back unchanged is not a new choice: names from before
            # this rule stay usable.
            refusal = None if username == user.username else username_refusal(username)
            if refusal:
                return Response({'error': refusal}, status=status.HTTP_400_BAD_REQUEST)
            # Check if username is already taken
            if Account.objects.exclude(id=user.id).filter(username=username).exists():
                return Response(
                    {'error': 'Username already taken'},
                    status=status.HTTP_400_BAD_REQUEST
                )
        
        # Check if email is already taken
        if email and Account.objects.exclude(id=user.id).filter(email=email).exists():
            return Response(
                {'error': 'Email already in use'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # APP-10: when email verification is enabled, a new email goes "pending" and
        # only takes effect after the confirmation link is followed.
        email_verification = settings.EMAIL_VERIFICATION_REQUIRED
        email_change_requested = bool(email) and email != user.email
        needs_confirmation = email_change_requested and email_verification

        # The production dummy backend reports success while discarding every message.
        if needs_confirmation and settings.EMAIL_BACKEND == 'django.core.mail.backends.dummy.EmailBackend':
            return self._email_send_failed(user)

        # Stage only the requested fields. Never save or roll back a whole account
        # snapshot across mail I/O.
        changes = {}
        updated_fields = []
        if username:
            changes['username'] = username
            updated_fields.append('username')
        if email_change_requested and not email_verification:
            # Legacy immediate change (password already verified above).
            changes['email'] = email
            updated_fields.append('email')
        if first_name is not None:
            changes['first_name'] = first_name
            updated_fields.append('name')
        if last_name is not None:
            changes['last_name'] = last_name
            if 'name' not in updated_fields:
                updated_fields.append('name')

        # Clear failed attempts on successful password verification
        if current_password:
            clear_sensitive_action_attempts(user.id, action_type)

        if needs_confirmation:
            from user.email_verification import send_email_change_confirmation

            issued = timezone.now().replace(microsecond=0)  # Signed tokens use whole seconds.
            # Reuse a successful request on retry, but allow a new link after expiry.
            if (user.pending_email != email or user.pending_email_sent_at is None
                    or (issued - user.pending_email_sent_at).total_seconds() >= settings.EMAIL_CHANGE_TOKEN_TTL):
                language = (request.data.get('language') or 'en').split('-')[0].lower()
                recipient = copy(user)
                recipient.username = username or user.username
                try:
                    sent = send_email_change_confirmation(recipient, email, language=language)
                except (OSError, ValueError):
                    sent = False
                if not sent:
                    audit_log.warning("Email-change confirmation send failed for user=%s", user.pk)
                    return self._email_send_failed(user)
                changes.update(pending_email=email, pending_email_sent_at=issued)

        # A newer edit or confirmation may have won while delivery was in progress.
        # Commit the whole PATCH in one conditional write, with no locks during SMTP.
        original = {field: getattr(user, field) for field in changes}
        if needs_confirmation:
            original.update(email=user.email, pending_email=user.pending_email,
                            pending_email_sent_at=user.pending_email_sent_at, password=user.password)
        if changes:
            try:
                with transaction.atomic():
                    saved = Account.objects.filter(pk=user.pk, **original).update(**changes)
            except IntegrityError:
                if not username or not Account.objects.exclude(pk=user.pk).filter(username=username).exists():
                    raise
                saved = False
            user.refresh_from_db()
            if not saved:
                return Response({
                    'error': 'The profile changed. Review the saved details and try again.',
                    'code': 'profile_conflict', 'user': ProfileSerializer(user).data,
                }, status=status.HTTP_409_CONFLICT)

        if needs_confirmation:
            return Response({
                'message': 'Confirmation email sent',
                'code': 'email_confirmation_sent',
                'pending_email': email,
                'user': ProfileSerializer(user).data,
            })

        return Response({
            'message': f'{" and ".join(updated_fields).capitalize()} updated successfully' if updated_fields else 'No changes',
            'user': ProfileSerializer(user).data
        })


class EmailConfirmView(APIView):
    """Confirm a pending email change via a signed link (APP-10).

    Public + session-less on purpose: the unforgeable, short-lived token is the
    proof that the requester controls the new mailbox.
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        from django.core import signing
        from user.email_verification import load_email_change_token

        token = request.data.get('token', '')
        if not token:
            return Response({'error': 'Missing token', 'code': 'invalid'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            data = load_email_change_token(token)
        except signing.SignatureExpired:
            return Response({'error': 'This confirmation link has expired.', 'code': 'expired'},
                            status=status.HTTP_400_BAD_REQUEST)
        except signing.BadSignature:
            return Response({'error': 'This confirmation link is invalid.', 'code': 'invalid'},
                            status=status.HTTP_400_BAD_REQUEST)

        new_email = data.get('email')
        try:
            user = Account.objects.get(pk=data.get('uid'))
        except Account.DoesNotExist:
            return Response({'error': 'This confirmation link is invalid.', 'code': 'invalid'},
                            status=status.HTTP_400_BAD_REQUEST)

        # Single-use: the address must still be the one currently pending.
        if not new_email or user.pending_email != new_email:
            return Response({'error': 'This confirmation link is no longer valid.', 'code': 'invalid'},
                            status=status.HTTP_400_BAD_REQUEST)

        taken = Account.objects.exclude(pk=user.pk).filter(email=new_email).exists()
        # A new request can replace this one during the availability check.
        pending = Account.objects.filter(
            pk=user.pk, pending_email=new_email, pending_email_sent_at=user.pending_email_sent_at,
        )
        changes = {'pending_email': None, 'pending_email_sent_at': None}
        if not taken:
            changes['email'] = new_email
        if not pending.update(**changes):
            return Response({'error': 'This confirmation link is no longer valid.', 'code': 'invalid'},
                            status=status.HTTP_400_BAD_REQUEST)
        if taken:
            return Response({'error': 'That email address is already in use.', 'code': 'email_taken'},
                            status=status.HTTP_400_BAD_REQUEST)

        audit_log.info("Email change confirmed for user=%s", user.username)
        return Response({'message': 'Email confirmed', 'code': 'confirmed', 'email': new_email})


class ChangePasswordView(ApiBaseView):
    """Change user password with brute-force protection"""
    
    def post(self, request):
        """Change password"""
        from common.rate_limiter import (
            is_sensitive_action_locked,
            record_sensitive_action_failure,
            clear_sensitive_action_attempts,
            SENSITIVE_ACTION_MAX_ATTEMPTS,
        )
        
        user = request.user
        action_type = CHANGE_PASSWORD_ACTION
        
        # Check if locked out
        locked, remaining_seconds = is_sensitive_action_locked(user.id, action_type)
        if locked:
            return Response(
                {
                    'error': 'Too many failed attempts. Please try again later.',
                    'locked': True,
                    'remaining_seconds': remaining_seconds,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        
        current_password = request.data.get('current_password')
        new_password = request.data.get('new_password')
        
        if not current_password or not new_password:
            return Response(
                {'error': 'Current and new password are required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Verify current password
        if not user.check_password(current_password):
            attempts, is_now_locked, lockout_duration = record_sensitive_action_failure(user.id, action_type)
            
            if is_now_locked:
                return Response(
                    {
                        'error': f'Too many failed attempts. Locked for {lockout_duration // 60} minutes.',
                        'locked': True,
                        'remaining_seconds': lockout_duration,
                    },
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            
            remaining = SENSITIVE_ACTION_MAX_ATTEMPTS - attempts
            return Response(
                {
                    'error': 'Current password is incorrect',
                    'remaining_attempts': remaining,
                },
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        # New password must differ from the current one. This is essential for the
        # forced first-run change (APP-01): a weak bootstrap password must not be
        # "changed" back to itself.
        if new_password == current_password:
            return Response(
                {'error': 'New password must be different from the current password',
                 'password_codes': ['password_same_as_current']},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Enforce Django's configured password validators (length/common/numeric/
        # similarity). `password_codes` lets the SPA show a localized message (APP-07).
        from user.password_policy import check_password_strength
        messages, codes = check_password_strength(new_password, user=user)
        if codes:
            return Response(
                {'error': ' '.join(messages), 'password_codes': codes},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Clear failed attempts on success
        clear_sensitive_action_attempts(user.id, action_type)

        # Set new password and clear any forced-change requirement
        user.set_password(new_password)
        user.password_change_required = False
        user.save()

        # Only the session that authenticated this change should survive it.
        if isinstance(request.successful_authenticator, SessionAuthentication):
            update_session_auth_hash(request, user)

        # Keep rotating the compatibility token for programmatic clients.
        Token.objects.filter(user=user).delete()
        new_token = Token.objects.create(user=user)
        
        return Response({
            'message': 'Password changed successfully',
            'token': new_token.key,
        })


class LoginView(APIView):
    """Login endpoint with rate limiting and lockout protection"""
    permission_classes = [NotFromAnotherSite]
    authentication_classes = []  # No auth required, exempt from CSRF
    
    # Apply stricter throttling to login endpoint
    from common.rate_limiter import LoginRateThrottle
    throttle_classes = [LoginRateThrottle]

    def post(self, request):
        """Authenticate user with brute-force protection"""
        from common.rate_limiter import (
            is_locked_out, 
            record_failed_attempt, 
            clear_login_attempts,
            get_remaining_attempts,
            remember_successful_login,
            MAX_LOGIN_ATTEMPTS
        )
        
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        username = serializer.validated_data['username']
        
        # Check if locked out BEFORE attempting authentication
        locked, remaining_seconds = is_locked_out(request, username)
        if locked:
            remaining_minutes = remaining_seconds // 60
            return Response(
                {
                    'error': 'Account temporarily locked due to too many failed login attempts',
                    'locked': True,
                    'remaining_seconds': remaining_seconds,
                    'remaining_minutes': remaining_minutes,
                    'message': f'Please try again in {remaining_minutes} minutes'
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )

        user = authenticate(
            username=username,
            password=serializer.validated_data['password']
        )

        if not user:
            # Record failed attempt
            attempts, is_now_locked, lockout_duration = record_failed_attempt(request, username)
            client_ip = get_client_ip(request)
            
            if is_now_locked:
                lockout_minutes = lockout_duration // 60
                audit_log.warning(
                    "Login lockout triggered for user=%s ip=%s attempts=%d",
                    username, client_ip, attempts
                )
                return Response(
                    {
                        'error': f'Too many failed login attempts. Account locked for {lockout_minutes} minutes.',
                        'locked': True,
                        'remaining_seconds': lockout_duration,
                        'remaining_minutes': lockout_minutes,
                    },
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            
            remaining = MAX_LOGIN_ATTEMPTS - attempts
            audit_log.warning(
                "Failed login attempt for user=%s ip=%s remaining=%d",
                username, client_ip, remaining
            )
            return Response(
                {
                    'error': 'Invalid credentials',
                    'remaining_attempts': remaining,
                    'message': f'Invalid credentials. {remaining} attempt(s) remaining before lockout.'
                },
                status=status.HTTP_401_UNAUTHORIZED
            )

        # Check if 2FA is enabled
        if user.two_factor_enabled:
            two_factor_code = serializer.validated_data.get('two_factor_code')
            
            if not two_factor_code:
                return Response({
                    'requires_2fa': True,
                    'message': 'Two-factor authentication required'
                }, status=status.HTTP_200_OK)
            
            # Verify TOTP code (secret is encrypted at rest — decrypt to verify)
            if verify_account_totp(user, two_factor_code):
                pass  # Code is valid, continue login
            # Check backup codes (stored hashed; consumed on use)
            elif verify_and_consume_backup_code(user, two_factor_code):
                user.save()
            else:
                # Record failed 2FA attempt too
                attempts, is_now_locked, lockout_duration = record_failed_attempt(request, username)
                
                if is_now_locked:
                    lockout_minutes = lockout_duration // 60
                    return Response(
                        {
                            'error': f'Too many failed attempts. Account locked for {lockout_minutes} minutes.',
                            'locked': True,
                            'remaining_seconds': lockout_duration,
                        },
                        status=status.HTTP_429_TOO_MANY_REQUESTS
                    )
                
                return Response(
                    {'error': 'Invalid two-factor code'},
                    status=status.HTTP_401_UNAUTHORIZED
                )

        # Successful login - clear any failed attempts
        clear_login_attempts(request, username)
        remember_successful_login(request, username)
        audit_log.info(
            "Successful login user=%s ip=%s 2fa=%s",
            username, get_client_ip(request), user.two_factor_enabled
        )
        
        login(request, user)

        response_data = {
            'session_authenticated': True,
            'user': AccountSerializer(user).data,
        }

        # Compatibility path for non-browser/programmatic clients that still
        # require token auth. Browser clients should rely on HttpOnly session cookie.
        if request.data.get('return_token'):
            with transaction.atomic():
                Account.objects.select_for_update().get(pk=user.pk)
                token, created = Token.objects.select_for_update().get_or_create(user=user)
                if not created and is_token_expired(token):
                    token.delete()
                    token = Token.objects.create(user=user)
            response_data['token'] = token.key

        return Response(response_data)


class LogoutView(ApiBaseView):
    """Logout endpoint"""

    def post(self, request):
        """Logout user and delete token"""
        # Delete the user's token for security
        if request.user.is_authenticated:
            audit_log.info(
                "Logout user=%s ip=%s",
                request.user.username, get_client_ip(request)
            )
            try:
                Token.objects.filter(user=request.user).delete()
            except Token.DoesNotExist:
                pass
        
        logout(request)
        return Response({'message': 'Logged out successfully'})


REGISTRATION_CLOSED = {
    'error': 'Public registration is disabled',
    'message': 'New users can only be created by administrators. Please contact your system administrator for account creation.',
}


class RegisterView(APIView):
    """Tells a visitor that accounts are made by an administrator. There is no public sign-up."""
    permission_classes = [AllowAny]

    def post(self, request):
        return Response(REGISTRATION_CLOSED, status=status.HTTP_403_FORBIDDEN)


class UserConfigView(ApiBaseView):
    """User configuration endpoint"""

    def get(self, request):
        """Get user configuration"""
        from user.models import UserConfig
        
        # Get or create user config
        config, created = UserConfig.objects.get_or_create(user=request.user)
        serializer = UserConfigSerializer(config)
        return Response(serializer.data)

    def post(self, request):
        """Update user configuration"""
        from user.models import UserConfig
        
        # Validate before even creating a first preferences row. Write only the supplied fields.
        serializer = UserConfigSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        config, _ = UserConfig.objects.update_or_create(user=request.user, defaults=serializer.validated_data)
        
        return Response({
            'message': 'Settings saved successfully',
            'config': UserConfigSerializer(config).data
        })


class TwoFactorStatusView(ApiBaseView):
    """Get 2FA status"""

    def get(self, request):
        """Get 2FA status for current user"""
        user = request.user
        serializer = TwoFactorStatusSerializer({
            'enabled': user.two_factor_enabled,
            'backup_codes_count': len(user.backup_codes) if user.backup_codes else 0
        })
        return Response(serializer.data)


class TwoFactorSetupView(ApiBaseView):
    """Setup 2FA.

    The answer holds the new secret, so a session or token is not enough to get one: it could
    lock the owner out. The password is required, and while 2FA is enabled setup is refused.
    Changing authenticator means disabling first, which takes a current code or a backup code.
    """

    def post(self, request):
        """Generate 2FA secret and QR code"""
        from common.rate_limiter import (
            is_sensitive_action_locked,
            record_sensitive_action_failure,
            clear_sensitive_action_attempts,
            SENSITIVE_ACTION_MAX_ATTEMPTS,
        )

        user = request.user

        locked, remaining_seconds = is_sensitive_action_locked(user.id, CHANGE_PASSWORD_ACTION)
        if locked:
            return Response(
                {
                    'error': 'Too many failed attempts. Please try again later.',
                    'locked': True,
                    'remaining_seconds': remaining_seconds,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )

        serializer = TwoFactorSetupRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        if not user.check_password(serializer.validated_data['password']):
            attempts, is_now_locked, lockout_duration = record_sensitive_action_failure(
                user.id, CHANGE_PASSWORD_ACTION
            )
            if is_now_locked:
                return Response(
                    {
                        'error': f'Too many failed attempts. Locked for {lockout_duration // 60} minutes.',
                        'locked': True,
                        'remaining_seconds': lockout_duration,
                    },
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            return Response(
                {
                    'error': 'Current password is incorrect',
                    'remaining_attempts': SENSITIVE_ACTION_MAX_ATTEMPTS - attempts,
                },
                status=status.HTTP_401_UNAUTHORIZED
            )
        clear_sensitive_action_attempts(user.id, CHANGE_PASSWORD_ACTION)

        # Generate new secret
        secret = generate_totp_secret()
        uri = get_totp_uri(secret, user.username)
        qr_code = generate_qr_code(uri)
        
        # Generate backup codes
        backup_codes = generate_backup_codes()

        # Store secret encrypted and codes hashed (not enabled yet). The raw
        # secret/codes are returned ONCE in this response for the user to save.
        # Checked by the write itself, so enabling 2FA at the same moment is not overwritten.
        stored = Account.objects.filter(pk=user.pk, two_factor_enabled=False).update(
            two_factor_secret=encrypt_secret(secret), backup_codes=hash_backup_codes(backup_codes),
        )
        if not stored:
            audit_log.warning("Refused 2FA setup while enabled user=%s ip=%s", user.username, get_client_ip(request))
            return Response(
                {'error': 'Two-factor authentication is already enabled. Disable it first to set it up again.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        serializer = TwoFactorSetupSerializer({
            'secret': secret,
            'qr_code': qr_code,
            'backup_codes': backup_codes
        })
        return Response(serializer.data)


class TwoFactorVerifyView(ApiBaseView):
    """Verify and enable 2FA with brute-force protection"""

    def post(self, request):
        """Verify 2FA code and enable"""
        from common.rate_limiter import (
            is_sensitive_action_locked,
            record_sensitive_action_failure,
            clear_sensitive_action_attempts,
            SENSITIVE_ACTION_MAX_ATTEMPTS,
        )
        
        user = request.user
        action_type = '2fa_verify'
        
        # Check if locked out
        locked, remaining_seconds = is_sensitive_action_locked(user.id, action_type)
        if locked:
            return Response(
                {
                    'error': 'Too many failed attempts. Please try again later.',
                    'locked': True,
                    'remaining_seconds': remaining_seconds,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        
        serializer = TwoFactorVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        code = serializer.validated_data['code']
        
        if not user.two_factor_secret:
            return Response(
                {'error': 'No 2FA setup found. Please setup 2FA first.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        if verify_account_totp(user, code):
            clear_sensitive_action_attempts(user.id, action_type)
            user.two_factor_enabled = True
            user.save()
            return Response({
                'message': 'Two-factor authentication enabled successfully',
                'enabled': True
            })
        
        # Record failed attempt
        attempts, is_now_locked, lockout_duration = record_sensitive_action_failure(user.id, action_type)
        
        if is_now_locked:
            return Response(
                {
                    'error': f'Too many failed attempts. Locked for {lockout_duration // 60} minutes.',
                    'locked': True,
                    'remaining_seconds': lockout_duration,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        
        remaining = SENSITIVE_ACTION_MAX_ATTEMPTS - attempts
        return Response(
            {
                'error': 'Invalid verification code',
                'remaining_attempts': remaining,
            },
            status=status.HTTP_400_BAD_REQUEST
        )


class TwoFactorDisableView(ApiBaseView):
    """Disable 2FA with brute-force protection"""

    def post(self, request):
        """Disable 2FA for user"""
        from common.rate_limiter import (
            is_sensitive_action_locked,
            record_sensitive_action_failure,
            clear_sensitive_action_attempts,
            SENSITIVE_ACTION_MAX_ATTEMPTS,
        )
        
        user = request.user
        action_type = '2fa_disable'
        
        # Check if locked out
        locked, remaining_seconds = is_sensitive_action_locked(user.id, action_type)
        if locked:
            return Response(
                {
                    'error': 'Too many failed attempts. Please try again later.',
                    'locked': True,
                    'remaining_seconds': remaining_seconds,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        
        serializer = TwoFactorProofSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        code = serializer.validated_data['code']
        
        if not user.two_factor_enabled:
            return Response(
                {'error': 'Two-factor authentication is not enabled'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Verify code before disabling (TOTP secret encrypted; backup codes hashed)
        if verify_account_totp(user, code) or verify_and_consume_backup_code(user, code):
            clear_sensitive_action_attempts(user.id, action_type)
            user.two_factor_enabled = False
            user.two_factor_secret = None
            user.backup_codes = []
            user.save()
            return Response({
                'message': 'Two-factor authentication disabled successfully',
                'enabled': False
            })
        
        # Record failed attempt
        attempts, is_now_locked, lockout_duration = record_sensitive_action_failure(user.id, action_type)
        
        if is_now_locked:
            return Response(
                {
                    'error': f'Too many failed attempts. Locked for {lockout_duration // 60} minutes.',
                    'locked': True,
                    'remaining_seconds': lockout_duration,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        
        remaining = SENSITIVE_ACTION_MAX_ATTEMPTS - attempts
        return Response(
            {
                'error': 'Invalid verification code',
                'remaining_attempts': remaining,
            },
            status=status.HTTP_400_BAD_REQUEST
        )


class TwoFactorRegenerateCodesView(ApiBaseView):
    """Regenerate backup codes - requires 2FA verification"""

    def post(self, request):
        """Generate new backup codes (requires current 2FA code for security)"""
        from common.rate_limiter import (
            is_sensitive_action_locked,
            record_sensitive_action_failure,
            clear_sensitive_action_attempts,
            SENSITIVE_ACTION_MAX_ATTEMPTS,
        )
        
        user = request.user
        action_type = '2fa_regenerate'
        
        if not user.two_factor_enabled:
            return Response(
                {'error': 'Two-factor authentication is not enabled'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Check if locked out
        locked, remaining_seconds = is_sensitive_action_locked(user.id, action_type)
        if locked:
            return Response(
                {
                    'error': 'Too many failed attempts. Please try again later.',
                    'locked': True,
                    'remaining_seconds': remaining_seconds,
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )
        
        # Require current 2FA code to regenerate backup codes
        code = request.data.get('code', '').strip()
        if not code:
            return Response(
                {'error': 'Current 2FA code is required to regenerate backup codes'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Verify the 2FA code (but NOT a backup code - we're regenerating those!)
        if not verify_account_totp(user, code):
            attempts, is_now_locked, lockout_duration = record_sensitive_action_failure(user.id, action_type)
            
            if is_now_locked:
                return Response(
                    {
                        'error': f'Too many failed attempts. Locked for {lockout_duration // 60} minutes.',
                        'locked': True,
                        'remaining_seconds': lockout_duration,
                    },
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            
            remaining = SENSITIVE_ACTION_MAX_ATTEMPTS - attempts
            return Response(
                {
                    'error': 'Invalid 2FA code',
                    'remaining_attempts': remaining,
                },
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Clear failed attempts on success
        clear_sensitive_action_attempts(user.id, action_type)
        
        # Generate new backup codes — store hashed, return raw ONCE in this response.
        backup_codes = generate_backup_codes()
        user.backup_codes = hash_backup_codes(backup_codes)
        user.save()

        return Response({
            'backup_codes': backup_codes,
            'message': 'Backup codes regenerated successfully'
        })


class TwoFactorDownloadCodesView(ApiBaseView):
    """Backup-code download.

    APP-03: backup codes are now stored hashed and cannot be reconstructed, so they
    can only be saved at generation time (setup/regenerate). This endpoint therefore
    no longer returns codes — clients must regenerate to obtain a fresh, downloadable
    set. Kept for backward-compatibility with a clear, machine-readable response.
    """

    def get(self, request):
        return Response(
            {
                'error': 'Backup codes can only be saved when generated. Regenerate your codes to download a new set.',
                'code': 'codes_not_retrievable',
            },
            status=status.HTTP_410_GONE
        )


class AvatarUploadView(APIView):
    """Upload user avatar"""
    parser_classes = [MultiPartParser, FormParser]

    # Avatar directory - persistent storage (module-level, derived from DATA_DIR)
    AVATAR_DIR = AVATAR_DIR
    MAX_SIZE = 20 * 1024 * 1024  # 20MB

    def post(self, request):
        """Upload custom avatar image.

        APP-09: the image is validated by its actual bytes (magic bytes) and
        re-encoded through Pillow rather than trusting the client Content-Type.
        This rejects renamed/polyglot/SVG files and strips metadata.
        """
        import re as _re
        from user.avatar_utils import process_avatar_image, InvalidAvatarImage

        if 'avatar' not in request.FILES:
            return Response(
                {'error': 'No avatar file provided', 'code': 'no_file'},
                status=status.HTTP_400_BAD_REQUEST
            )

        avatar_file = request.FILES['avatar']

        # Validate file size before reading it into memory.
        if avatar_file.size and avatar_file.size > self.MAX_SIZE:
            return Response(
                {'error': f'File too large. Maximum size is {self.MAX_SIZE // (1024*1024)}MB',
                 'code': 'file_too_large'},
                status=status.HTTP_400_BAD_REQUEST
            )

        raw = avatar_file.read()
        if len(raw) > self.MAX_SIZE:
            return Response(
                {'error': f'File too large. Maximum size is {self.MAX_SIZE // (1024*1024)}MB',
                 'code': 'file_too_large'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Validate (magic bytes) + re-encode. The server decides the format/extension.
        try:
            data, ext = process_avatar_image(raw)
        except InvalidAvatarImage as exc:
            return Response({'error': exc.message, 'code': exc.code}, status=status.HTTP_400_BAD_REQUEST)

        # Create avatars directory if it doesn't exist
        self.AVATAR_DIR.mkdir(parents=True, exist_ok=True)

        # Generate safe filename: <sanitized-username>_timestamp_random.ext
        safe_username = _re.sub(r'[^A-Za-z0-9_-]', '_', request.user.username) or 'user'
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"{safe_username}_{timestamp}_{secrets.token_hex(AVATAR_NAME_RANDOM_BYTES)}{ext}"
        filepath = self.AVATAR_DIR / filename

        # Write the re-encoded bytes (never the original upload), then point the account at
        # them. The previous image stays until that has committed.
        _write_avatar_durably(filepath, data)
        try:
            _point_avatar_at(request.user, f"avatars/{filename}", self.AVATAR_DIR)
        except DatabaseError:
            remove_avatar_file(filepath)
            raise

        return Response({
            'message': 'Avatar uploaded successfully',
            'avatar': request.user.avatar
        })
    
    def delete(self, request):
        """Remove custom avatar and reset to default"""
        _point_avatar_at(request.user, None, self.AVATAR_DIR)

        return Response({
            'message': 'Avatar removed successfully'
        })


class AvatarPresetView(ApiBaseView):
    """Set preset avatar"""

    def post(self, request):
        """Set preset avatar (1-5)"""
        preset = request.data.get('preset')
        
        if not preset or not str(preset).isdigit():
            return Response(
                {'error': 'Invalid preset number'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        preset_num = int(preset)
        if preset_num < 1 or preset_num > 5:
            return Response(
                {'error': 'Preset must be between 1 and 5'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        _point_avatar_at(request.user, f"{PRESET_AVATAR_PREFIX}{preset_num}", AVATAR_DIR)

        return Response({
            'message': 'Preset avatar set successfully',
            'avatar': request.user.avatar
        })


class AvatarFileView(APIView):
    """Serve avatar files"""
    
    def get(self, request, filename):
        """Serve avatar file"""
        avatar_dir = AVATAR_DIR
        filepath = avatar_dir / filename
        
        # Security: validate path
        if not filepath.resolve().is_relative_to(avatar_dir.resolve()):
            return Response(
                {'error': 'Invalid path'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        if not filepath.exists():
            return Response(
                {'error': 'Avatar not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        # Determine content type
        content_type, _ = mimetypes.guess_type(str(filepath))
        if not content_type:
            content_type = 'application/octet-stream'
        
        return FileResponse(open(filepath, 'rb'), content_type=content_type)


class APIKeyListCreateView(ApiBaseView):
    """List and create API keys"""
    
    def get(self, request):
        """List all API keys for the current user"""
        api_keys = APIKey.objects.filter(user=request.user)
        serializer = APIKeySerializer(api_keys, many=True)
        return Response(serializer.data)
    
    def post(self, request):
        """Create a new API key"""
        from django.utils import timezone
        from datetime import timedelta
        
        serializer = APIKeyCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        data = serializer.validated_data
        
        # Create the API key
        api_key, raw_key = APIKey.create_for_user(
            user=request.user,
            name=data.get('name', 'Widget API Key'),
            permission=data.get('permission', 'read'),
        )
        
        # Update scopes
        api_key.scope_stats = data.get('scope_stats', True)
        api_key.scope_audio = data.get('scope_audio', False)
        api_key.scope_channels = data.get('scope_channels', False)
        api_key.scope_playlists = data.get('scope_playlists', False)
        api_key.scope_downloads = data.get('scope_downloads', False)
        
        # Set expiry if specified
        expires_in_days = data.get('expires_in_days')
        if expires_in_days:
            api_key.expires_at = timezone.now() + timedelta(days=expires_in_days)
        
        api_key.save()
        
        # Return the response with the raw key (only shown once!)
        return Response({
            'id': api_key.id,
            'name': api_key.name,
            'key': raw_key,
            'key_prefix': api_key.key_prefix,
            'permission': api_key.permission,
            'created_at': api_key.created_at,
            'message': 'Save this API key! It will only be shown once.',
        }, status=status.HTTP_201_CREATED)


class APIKeyDetailView(ApiBaseView):
    """Manage individual API keys"""
    
    def get(self, request, key_id):
        """Get API key details"""
        try:
            api_key = APIKey.objects.get(id=key_id, user=request.user)
        except APIKey.DoesNotExist:
            return Response(
                {'error': 'API key not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        serializer = APIKeySerializer(api_key)
        return Response(serializer.data)
    
    def patch(self, request, key_id):
        """Update API key (name, permissions, active status)"""
        try:
            api_key = APIKey.objects.get(id=key_id, user=request.user)
        except APIKey.DoesNotExist:
            return Response(
                {'error': 'API key not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        serializer = APIKeySerializer(api_key, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
    
    def delete(self, request, key_id):
        """Delete an API key"""
        try:
            api_key = APIKey.objects.get(id=key_id, user=request.user)
        except APIKey.DoesNotExist:
            return Response(
                {'error': 'API key not found'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        api_key.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
