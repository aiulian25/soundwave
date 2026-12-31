import { useState, useEffect, useRef } from 'react';
import {
  Box,
  TextField,
  Button,
  Typography,
  InputAdornment,
  IconButton,
  Alert,
} from '@mui/material';
import PersonOutlineIcon from '@mui/icons-material/PersonOutline';
import LockOutlinedIcon from '@mui/icons-material/LockOutlined';
import VisibilityOutlinedIcon from '@mui/icons-material/VisibilityOutlined';
import VisibilityOffOutlinedIcon from '@mui/icons-material/VisibilityOffOutlined';
import ArrowForwardIcon from '@mui/icons-material/ArrowForward';
import LockClockIcon from '@mui/icons-material/LockClock';
import FingerprintIcon from '@mui/icons-material/Fingerprint';
import { browserSupportsWebAuthn, startAuthentication } from '@simplewebauthn/browser';
import { userAPI, ensureCsrfCookie } from '../api/client';
import { useTranslation } from 'react-i18next';
import { isDismissedPasskeyPrompt } from '../utils/passkeys';
import { isCompleteTwoFactorCode } from '../utils/twoFactorCode';
import { BrowserDataNotCleared, pendingLogout } from '../utils/accountData';

interface LoginPageProps {
  onLoginSuccess: (passwordChangeRequired?: boolean, accountId?: number) => Promise<void>;
}

export default function LoginPage({ onLoginSuccess }: LoginPageProps) {
  const { t } = useTranslation();
  const identityRevision = useRef(0);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [requires2FA, setRequires2FA] = useState(false);
  const [twoFactorCode, setTwoFactorCode] = useState('');
  const [isLocked, setIsLocked] = useState(false);
  const [lockoutRemaining, setLockoutRemaining] = useState(0);
  const [remainingAttempts, setRemainingAttempts] = useState<number | null>(null);
  const [passkeyOffered, setPasskeyOffered] = useState(false);
  const loginRequest = useRef<AbortController | null>(null);

  // Another tab can lock this screen while a CSRF request or passkey prompt is open.
  useEffect(() => {
    const controller = new AbortController();
    loginRequest.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!browserSupportsWebAuthn()) return;
    userAPI
      .passkeyAvailability()
      .then((response) => setPasskeyOffered(response.data.usable && response.data.offered))
      .catch(() => setPasskeyOffered(false));
  }, []);

  // Countdown timer for lockout
  useEffect(() => {
    if (lockoutRemaining > 0) {
      const timer = setInterval(() => {
        setLockoutRemaining((prev) => {
          if (prev <= 1) {
            setIsLocked(false);
            setError('');
            return 0;
          }
          return prev - 1;
        });
      }, 1000);
      return () => clearInterval(timer);
    }
  }, [lockoutRemaining]);

  const formatLockoutTime = (seconds: number) => {
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${mins}:${secs.toString().padStart(2, '0')}`;
  };

  const handlePasskeyLogin = async () => {
    const signal = loginRequest.current?.signal;
    setError('');
    try {
      const options = await userAPI.passkeyLoginOptions();
      const credential = await startAuthentication({ optionsJSON: options.data });
      if (signal?.aborted || pendingLogout()) return;
      const response = await userAPI.passkeyLogin({ credential }, signal);
      if (signal?.aborted) return;
      await onLoginSuccess(response.data.user?.password_change_required === true, response.data.user?.id);
    } catch (passkeyError) {
      if (passkeyError instanceof BrowserDataNotCleared) {
        setError(t('login.errors.browserDataNotCleared'));
        return;
      }
      if (!isDismissedPasskeyPrompt(passkeyError)) {
        setError(t('login.errors.passkeyFailed'));
      }
    }
  };

  const canSubmit = !isLocked && (!requires2FA || isCompleteTwoFactorCode(twoFactorCode));

  const handleLogin = async () => {
    if (!canSubmit) return;
    const submittedRevision = identityRevision.current;
    const signal = loginRequest.current?.signal;
    
    try {
      await ensureCsrfCookie(signal);
      if (signal?.aborted || pendingLogout() || submittedRevision !== identityRevision.current) return;
      setRemainingAttempts(null);
      const response = await userAPI.login({ 
        username, 
        password,
        ...(requires2FA && { two_factor_code: twoFactorCode })
      }, signal);
      if (signal?.aborted) return;
      
      if (response.data.requires_2fa) {
        if (submittedRevision !== identityRevision.current) return;
        setRequires2FA(true);
        setError(t('login.errors.enter2fa'));
        return;
      }

      await onLoginSuccess(response.data.user?.password_change_required === true, response.data.user?.id);
    } catch (err: any) {
      if (err instanceof BrowserDataNotCleared) {
        setError(t('login.errors.browserDataNotCleared'));
        return;
      }
      const data = err.response?.data;
      
      // Check for lockout
      if (err.response?.status === 429 && data?.locked) {
        setIsLocked(true);
        setLockoutRemaining(data.remaining_seconds || 3600);
        setError(t('login.errors.accountLocked'));
        setRemainingAttempts(null);
        return;
      }
      
      if (submittedRevision !== identityRevision.current) return;

      // Check for remaining attempts warning
      if (data?.remaining_attempts !== undefined) {
        setRemainingAttempts(data.remaining_attempts);
        setError(t('login.errors.invalidCredentials'));
        return;
      }
      
      if (data?.requires_2fa) {
        setRequires2FA(true);
        setError(t('login.errors.enter2fa'));
      } else {
        setError(t('login.errors.invalidCredentialsOrCode'));
      }
    }
  };

  const handleKeyPress = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') {
      handleLogin();
    }
  };

  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        minHeight: '100vh',
        width: '100vw',
        background: 'linear-gradient(135deg, #0f172a 0%, #1e293b 50%, #0f172a 100%)',
        position: 'relative',
        overflow: 'auto',
      }}
    >
      {/* Logo Section - Top Half */}
      <Box
        sx={{
          flex: { xs: 0.6, sm: 1 },
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          padding: { xs: 3, sm: 4 },
          paddingTop: { xs: 6, sm: 8 },
        }}
      >
        {/* Animated Logo */}
        <Box
          component="img"
          src="/img/logo.png"
          alt={t('login.logoAlt')}
          sx={{
            width: { xs: 180, sm: 220 },
            height: { xs: 180, sm: 220 },
            borderRadius: '50%',
            mb: 3,
            boxShadow: '0 20px 60px rgba(34, 211, 238, 0.3)',
            border: '4px solid rgba(34, 211, 238, 0.2)',
            position: 'relative',
            animation: 'pulse 2s ease-in-out infinite',
            '@keyframes pulse': {
              '0%, 100%': {
                transform: 'scale(1)',
                boxShadow: '0 20px 60px rgba(34, 211, 238, 0.3)',
              },
              '50%': {
                transform: 'scale(1.05)',
                boxShadow: '0 25px 70px rgba(34, 211, 238, 0.5)',
              },
            },
          }}
        />

        {/* App Name */}
        <Typography
          sx={{
            fontSize: { xs: '2.5rem', sm: '3.5rem' },
            fontWeight: 800,
            letterSpacing: '-0.03em',
            color: '#22d3ee',
            textAlign: 'center',
            textShadow: '0 4px 20px rgba(34, 211, 238, 0.4)',
            mb: 1,
          }}
        >
          SoundWave
        </Typography>
        <Typography
          sx={{
            fontSize: { xs: '0.9rem', sm: '1rem' },
            color: '#94a3b8',
            textAlign: 'center',
            fontWeight: 500,
          }}
        >
          {t('login.tagline')}
        </Typography>
      </Box>

      {/* Login Form Section - Bottom Half */}
      <Box
        sx={{
          flex: { xs: 1, sm: 1.2 },
          backgroundColor: 'rgba(30, 41, 59, 0.8)',
          backdropFilter: 'blur(20px)',
          borderTopLeftRadius: { xs: 32, sm: 40 },
          borderTopRightRadius: { xs: 32, sm: 40 },
          padding: { xs: 3, sm: 4 },
          paddingTop: { xs: 4, sm: 5 },
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          border: '1px solid rgba(34, 211, 238, 0.1)',
          borderBottom: 'none',
        }}
      >
        <Box
          sx={{
            width: '100%',
            maxWidth: { xs: '100%', sm: 420 },
            padding: { xs: 0, sm: 2 },
          }}
        >
          <Typography
            variant="h4"
            sx={{
              color: '#f8fafc',
              fontWeight: 700,
              marginBottom: { xs: 3, sm: 4 },
              fontSize: { xs: '1.5rem', sm: '1.75rem' },
              textAlign: 'center',
            }}
          >
            {t('login.welcomeBack')}
          </Typography>

          {/* Username Field */}
          <TextField
            fullWidth
            name="username"
            autoComplete="username"
            placeholder={t('login.username')}
            value={username}
            onChange={(e) => {
              identityRevision.current++;
              setUsername(e.target.value);
              setRequires2FA(false);
              setTwoFactorCode('');
              setRemainingAttempts(null);
              if (!isLocked) setError('');
            }}
            onKeyPress={handleKeyPress}
            autoFocus
            inputProps={{ 'data-testid': 'login-username' }}
            sx={{
              marginBottom: 2,
              '& .MuiOutlinedInput-root': {
                backgroundColor: 'rgba(15, 23, 42, 0.6)',
                borderRadius: 3,
                boxShadow: '0 2px 8px rgba(0, 0, 0, 0.3)',
                '& fieldset': {
                  borderColor: 'rgba(34, 211, 238, 0.2)',
                  borderWidth: 2,
                },
                '&:hover fieldset': {
                  borderColor: 'rgba(34, 211, 238, 0.4)',
                },
                '&.Mui-focused fieldset': {
                  borderColor: '#22d3ee',
                  borderWidth: 2,
                },
              },
              '& .MuiOutlinedInput-input': {
                padding: { xs: '14px 16px', sm: '16px 18px' },
                fontSize: '0.95rem',
                color: '#f8fafc',
              },
            }}
            InputProps={{
              startAdornment: (
                <InputAdornment position="start">
                  <PersonOutlineIcon sx={{ color: '#94a3b8', fontSize: 22 }} />
                </InputAdornment>
              ),
            }}
          />

          {/* Password Field */}
          <TextField
            fullWidth
            name="password"
            autoComplete="current-password"
            type={showPassword ? 'text' : 'password'}
            placeholder={t('login.password')}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onKeyPress={handleKeyPress}
            inputProps={{ 'data-testid': 'login-password' }}
            sx={{
              marginBottom: 1.5,
              '& .MuiOutlinedInput-root': {
                backgroundColor: 'rgba(15, 23, 42, 0.6)',
                borderRadius: 3,
                boxShadow: '0 2px 8px rgba(0, 0, 0, 0.3)',
                '& fieldset': {
                  borderColor: 'rgba(34, 211, 238, 0.2)',
                  borderWidth: 2,
                },
                '&:hover fieldset': {
                  borderColor: 'rgba(34, 211, 238, 0.4)',
                },
                '&.Mui-focused fieldset': {
                  borderColor: '#22d3ee',
                  borderWidth: 2,
                },
              },
              '& .MuiOutlinedInput-input': {
                padding: { xs: '14px 16px', sm: '16px 18px' },
                fontSize: '0.95rem',
                color: '#f8fafc',
              },
            }}
            InputProps={{
              startAdornment: (
                <InputAdornment position="start">
                  <LockOutlinedIcon sx={{ color: '#94a3b8', fontSize: 22 }} />
                </InputAdornment>
              ),
              endAdornment: (
                <InputAdornment position="end">
                  <IconButton
                    onClick={() => setShowPassword(!showPassword)}
                    edge="end"
                    aria-label={showPassword ? t('login.hidePassword') : t('login.showPassword')}
                    sx={{
                      backgroundColor: 'rgba(34, 211, 238, 0.2)',
                      borderRadius: '50%',
                      width: 36,
                      height: 36,
                      '&:hover': {
                        backgroundColor: 'rgba(34, 211, 238, 0.3)',
                      },
                    }}
                  >
                    {showPassword ? (
                      <VisibilityOffOutlinedIcon sx={{ color: '#22d3ee', fontSize: 18 }} />
                    ) : (
                      <VisibilityOutlinedIcon sx={{ color: '#22d3ee', fontSize: 18 }} />
                    )}
                  </IconButton>
                </InputAdornment>
              ),
            }}
          />

          {/* Two-Factor Code Field - shown only when 2FA is required */}
          {requires2FA && (
            <TextField
              fullWidth
              placeholder={t('login.twoFactorCode')}
              value={twoFactorCode}
              onChange={(e) => setTwoFactorCode(e.target.value)}
              onKeyPress={handleKeyPress}
              autoFocus
              autoComplete="one-time-code"
              inputProps={{ 'aria-label': t('login.twoFactorCode'), spellCheck: false }}
              sx={{
                marginBottom: 1.5,
                '& .MuiOutlinedInput-root': {
                  backgroundColor: 'rgba(15, 23, 42, 0.6)',
                  borderRadius: 3,
                  boxShadow: '0 2px 8px rgba(0, 0, 0, 0.3)',
                  '& fieldset': {
                    borderColor: 'rgba(34, 211, 238, 0.2)',
                    borderWidth: 2,
                  },
                  '&:hover fieldset': {
                    borderColor: 'rgba(34, 211, 238, 0.4)',
                  },
                  '&.Mui-focused fieldset': {
                    borderColor: '#22d3ee',
                    borderWidth: 2,
                  },
                },
                '& .MuiOutlinedInput-input': {
                  padding: '14px 16px',
                  fontSize: '0.95rem',
                  color: '#f8fafc',
                  textAlign: 'center',
                  fontVariantNumeric: 'tabular-nums',
                },
              }}
              InputProps={{
                startAdornment: (
                  <InputAdornment position="start">
                    <LockOutlinedIcon sx={{ color: '#94a3b8', fontSize: 22 }} />
                  </InputAdornment>
                ),
              }}
            />
          )}

          {/* Login Button */}
          <Button
            fullWidth
            variant="contained"
            onClick={handleLogin}
            data-testid="login-submit"
            sx={{
              background: 'linear-gradient(135deg, #22d3ee 0%, #06b6d4 100%)',
              color: '#0f172a',
              padding: { xs: '14px', sm: '16px' },
              borderRadius: 3,
              fontSize: '0.95rem',
              fontWeight: 700,
              textTransform: 'uppercase',
              letterSpacing: '0.5px',
              boxShadow: '0 4px 20px rgba(34, 211, 238, 0.4)',
              border: '1px solid rgba(34, 211, 238, 0.3)',
              '&:hover': {
                background: 'linear-gradient(135deg, #06b6d4 0%, #0891b2 100%)',
                boxShadow: '0 6px 30px rgba(34, 211, 238, 0.6)',
                transform: 'translateY(-2px)',
              },
              transition: 'all 0.3s ease',
              '&:disabled': {
                backgroundColor: 'rgba(100, 100, 100, 0.5)',
                color: 'rgba(255, 255, 255, 0.5)',
              },
            }}
            endIcon={isLocked ? <LockClockIcon /> : <ArrowForwardIcon />}
            disabled={!canSubmit}
          >
            {isLocked
              ? t('login.lockedCountdown', { time: formatLockoutTime(lockoutRemaining) })
              : t('login.loginButton')}
          </Button>

          {passkeyOffered && (
            <Button
              fullWidth
              variant="outlined"
              onClick={handlePasskeyLogin}
              data-testid="login-passkey"
              startIcon={<FingerprintIcon />}
              sx={{
                mt: 1.5,
                color: '#22d3ee',
                borderColor: 'rgba(34, 211, 238, 0.5)',
                borderRadius: 3,
                padding: { xs: '10px', sm: '12px' },
                '&:hover': { borderColor: '#22d3ee', backgroundColor: 'rgba(34, 211, 238, 0.08)' },
              }}
            >
              {t('login.passkeyButton')}
            </Button>
          )}

          {/* Lockout Warning */}
          {isLocked && (
            <Alert 
              severity="error" 
              icon={<LockClockIcon />}
              sx={{ 
                mt: 2,
                backgroundColor: 'rgba(239, 68, 68, 0.15)',
                border: '1px solid rgba(239, 68, 68, 0.3)',
                '& .MuiAlert-icon': { color: '#ef4444' },
              }}
            >
              <Typography variant="body2" fontWeight={600}>
                {t('login.accountTemporarilyLocked')}
              </Typography>
              <Typography variant="caption">
                {t('login.lockoutWait', { time: formatLockoutTime(lockoutRemaining) })}
              </Typography>
            </Alert>
          )}

          {/* Remaining Attempts Warning - show after any failed login */}
          {!isLocked && remainingAttempts !== null && (
            <Alert 
              severity={remainingAttempts <= 1 ? "error" : "warning"}
              sx={{ 
                mt: 2,
                backgroundColor: remainingAttempts <= 1 
                  ? 'rgba(239, 68, 68, 0.15)' 
                  : 'rgba(251, 191, 36, 0.15)',
                border: remainingAttempts <= 1 
                  ? '1px solid rgba(239, 68, 68, 0.3)' 
                  : '1px solid rgba(251, 191, 36, 0.3)',
              }}
            >
              <Typography variant="body2" fontWeight={600}>
                {remainingAttempts <= 1 ? t('login.lastAttempt') : t('login.invalidCredentials')}
              </Typography>
              <Typography variant="caption">
                {remainingAttempts === 0 
                  ? t('login.accountWillLockNext')
                  : remainingAttempts === 1
                    ? t('login.attemptsRemainingOne')
                    : t('login.attemptsRemainingOther', { count: remainingAttempts })
                }
              </Typography>
            </Alert>
          )}

          {/* Regular Error Message - only show when no attempts info (like 2FA errors) */}
          {error && !isLocked && remainingAttempts === null && (
            <Typography
              sx={{
                color: '#ef4444',
                fontSize: '0.875rem',
                marginTop: 2,
                textAlign: 'center',
                backgroundColor: 'rgba(239, 68, 68, 0.1)',
                padding: '8px 12px',
                borderRadius: 2,
                border: '1px solid rgba(239, 68, 68, 0.2)',
              }}
            >
              {error}
            </Typography>
          )}
        </Box>
      </Box>
    </Box>
  );
}
