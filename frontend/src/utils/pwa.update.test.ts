import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { pwaManager } from './pwa';

const LONGER_THAN_ANY_ACTIVATION_MS = 60_000;

describe('updating the app when the user asks for it', () => {
  let reload: ReturnType<typeof vi.spyOn>;
  let newWorkerTakesOver: () => void;

  /** A page whose worker registration is in the given state; `waiting` is the worker not yet in charge. */
  const pageWith = (waiting: { postMessage: (message: unknown) => void } | null) => {
    const listeners: Array<() => void> = [];
    newWorkerTakesOver = () => listeners.splice(0).forEach((listener) => listener());
    vi.stubGlobal('navigator', {
      ...navigator,
      serviceWorker: { addEventListener: (_: string, listener: () => void) => listeners.push(listener) },
    });
    (pwaManager as unknown as { registration: unknown }).registration = { waiting, update: vi.fn() };
  };

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    reload = vi.spyOn(window.location, 'reload').mockImplementation(() => undefined);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('loads the new version at once when the new worker is already in charge', async () => {
    pageWith(null);

    await pwaManager.updateServiceWorker();

    expect(reload).toHaveBeenCalledOnce();
  });

  it('tells a waiting worker to take over, and loads the new version only once it has', async () => {
    const waiting = { postMessage: vi.fn() };
    pageWith(waiting);

    const updating = pwaManager.updateServiceWorker();
    await vi.advanceTimersByTimeAsync(0);
    expect(waiting.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' });
    expect(reload).not.toHaveBeenCalled();

    newWorkerTakesOver();
    await updating;

    expect(reload).toHaveBeenCalledOnce();
  });

  it('fails without reloading when the waiting worker never takes over', async () => {
    pageWith({ postMessage: vi.fn() });

    const outcome = pwaManager.updateServiceWorker().catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(LONGER_THAN_ANY_ACTIVATION_MS);

    expect(await outcome).toBeInstanceOf(Error);
    expect(reload).not.toHaveBeenCalled();
  });

  it('does not reload when a worker takes over and nobody asked for an update', async () => {
    pageWith(null);

    newWorkerTakesOver();
    await vi.advanceTimersByTimeAsync(LONGER_THAN_ANY_ACTIVATION_MS);

    expect(reload).not.toHaveBeenCalled();
  });
});
