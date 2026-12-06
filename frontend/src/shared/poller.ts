// i18n-technical-start: visibility-aware SmartPoller with AbortController, seq guard, and backoff
export interface SmartPollerOptions {
  intervalMs: number;
  maxBackoffMs?: number;
  shouldPoll?: () => boolean;
  onTick: (signal: AbortSignal, seq: number) => Promise<void>;
  onError?: (error: unknown, consecutiveErrors: number) => void;
}

export class SmartPoller {
  private readonly baseIntervalMs: number;
  private readonly maxBackoffMs: number;
  private readonly shouldPollFn: () => boolean;
  private readonly onTickFn: (signal: AbortSignal, seq: number) => Promise<void>;
  private readonly onErrorFn?: (error: unknown, consecutiveErrors: number) => void;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private controller: AbortController | null = null;
  private seq = 0;
  private consecutiveErrors = 0;
  private running = false;
  private disposed = false;
  private readonly onVisibilityChange: () => void;

  constructor(options: SmartPollerOptions) {
    this.baseIntervalMs = Math.max(50, options.intervalMs);
    this.maxBackoffMs = Math.max(this.baseIntervalMs, options.maxBackoffMs ?? 15000);
    this.shouldPollFn = options.shouldPoll ?? (() => true);
    this.onTickFn = options.onTick;
    this.onErrorFn = options.onError;
    this.onVisibilityChange = () => {
      if (this.disposed || !this.running) return;
      if (this.isDocumentHidden()) {
        this.clearTimer();
      } else {
        void this.triggerNow();
      }
    };
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", this.onVisibilityChange);
    }
  }

  get currentSeq(): number {
    return this.seq;
  }

  get isRunning(): boolean {
    return this.running;
  }

  get errorCount(): number {
    return this.consecutiveErrors;
  }

  private isDocumentHidden(): boolean {
    return typeof document !== "undefined" && Boolean(document.hidden);
  }

  private clearTimer(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
  }

  private nextDelayMs(): number {
    if (this.consecutiveErrors <= 0) return this.baseIntervalMs;
    const factor = 2 ** Math.min(this.consecutiveErrors, 6);
    return Math.min(this.maxBackoffMs, this.baseIntervalMs * factor);
  }

  private scheduleNext(): void {
    this.clearTimer();
    if (this.disposed || !this.running || this.isDocumentHidden()) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.executeTick(false);
    }, this.nextDelayMs());
  }

  private async executeTick(forceImmediate: boolean): Promise<void> {
    if (this.disposed) return;
    if (!forceImmediate && (!this.running || this.isDocumentHidden())) return;
    if (!this.shouldPollFn()) {
      this.scheduleNext();
      return;
    }

    if (this.controller) {
      this.controller.abort();
      this.controller = null;
    }

    const controller = new AbortController();
    this.controller = controller;
    const seq = ++this.seq;

    try {
      await this.onTickFn(controller.signal, seq);
      if (seq === this.seq && !controller.signal.aborted) {
        this.consecutiveErrors = 0;
      }
    } catch (error) {
      const isAbort =
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === "AbortError") ||
        (error instanceof Error && error.name === "AbortError");
      if (!isAbort && seq === this.seq) {
        this.consecutiveErrors += 1;
        this.onErrorFn?.(error, this.consecutiveErrors);
      }
    } finally {
      if (this.controller === controller) {
        this.controller = null;
      }
      if (seq === this.seq && this.running && !this.disposed) {
        this.scheduleNext();
      }
    }
  }

  start(immediate = false): void {
    if (this.disposed) return;
    this.running = true;
    if (immediate) {
      void this.triggerNow();
    } else {
      this.scheduleNext();
    }
  }

  async triggerNow(): Promise<void> {
    if (this.disposed) return;
    this.clearTimer();
    await this.executeTick(true);
  }

  stop(): void {
    this.running = false;
    this.clearTimer();
    if (this.controller) {
      this.controller.abort();
      this.controller = null;
    }
  }

  dispose(): void {
    this.stop();
    this.disposed = true;
    if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
      document.removeEventListener("visibilitychange", this.onVisibilityChange);
    }
  }
}
// i18n-technical-end
