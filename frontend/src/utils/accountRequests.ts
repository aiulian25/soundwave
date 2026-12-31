// Shared by account cleanup and the stores it clears. Keep this independent of both.
export const DATA_OWNER_KEY = 'soundwave_data_owner';
export const LOGOUT_KEY = 'soundwave_pending_logout';
export const dataOwner = () => localStorage.getItem(DATA_OWNER_KEY);
export const cookieMarker = () => document.cookie.split('; ').find(part => part.startsWith(`${LOGOUT_KEY}=`))
  ?.slice(LOGOUT_KEY.length + 1);
export const pendingLogout = () => localStorage.getItem(LOGOUT_KEY) ?? cookieMarker() ?? null;

let requests = new AbortController();

export function retireAccountRequests() {
  const previous = requests;
  requests = new AbortController();
  previous.abort();
}

/** Keep the original signal even if the same user signs back in before a reply arrives. */
export function captureAccountRequest() {
  const owner = dataOwner();
  if (!owner || pendingLogout()) return null;
  const { signal } = requests;
  return {
    owner,
    signal,
    isCurrent: () => !signal.aborted && owner === dataOwner() && !pendingLogout(),
  };
}
