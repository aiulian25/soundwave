export function providerError(error: unknown) {
  const status = (error as { response?: { status?: number } } | null)?.response?.status;
  if (status === 504) return 'provider.timeout';
  if (status === 503) return 'provider.unavailable';
  return undefined;
}
