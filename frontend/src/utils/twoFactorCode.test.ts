import { describe, expect, it } from 'vitest';
import { isCompleteTwoFactorCode } from './twoFactorCode';

describe('two-factor sign-in input', () => {
  it.each(['012345', '000001', '0ABC-1234-DEF0', '1234-5678-9012'])('accepts a complete %s', (code) => {
    expect(isCompleteTwoFactorCode(code)).toBe(true);
  });

  it('keeps every partial formatted backup code out of the OTP path', () => {
    const backup = '1234-5678-9012';
    for (let length = 0; length < backup.length; length++) {
      expect(isCompleteTwoFactorCode(backup.slice(0, length))).toBe(false);
    }
  });

  it.each(['12345', '12345A', '1234567', 'ABCD1234EF56', 'ABCD-1234-ZZZZ', 'ABCD-1234-EF56X'])(
    'rejects malformed or overlong input %s without shortening it',
    (code) => expect(isCompleteTwoFactorCode(code)).toBe(false),
  );
});
