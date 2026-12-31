export const AUTHENTICATOR_CODE_LENGTH = 6;
export const BACKUP_CODE_LENGTH = 14;

/** A six-character prefix of a backup code includes a hyphen and is never an OTP. */
export function isCompleteTwoFactorCode(code: string): boolean {
  if (code.length === AUTHENTICATOR_CODE_LENGTH) return /^\d+$/.test(code);
  return code.length === BACKUP_CODE_LENGTH && /^[0-9A-F]{4}(-[0-9A-F]{4}){2}$/.test(code);
}
