import { WorkerBridgeProtocol as Protocol } from './WorkerBridgeProtocol';

export interface AttachmentTransaction {
  get<T>(key: string): Promise<T | undefined>;
  put<T>(key: string, value: T): Promise<void>;
  delete(key: string): Promise<boolean>;
}

type Reservation = {
  digest: string;
  uploadTicket: string;
  attachmentId: string;
  assistantIdentity: unknown;
  mimeType: string;
  sizeBytes: number;
  expiresAt: number;
};

/** Stores only bounded upload capabilities, never attachment contents. */
export class WorkerAttachmentUploads {
  static readonly storageKey = 'attachment-reservations';
  static readonly tokenPattern = /^[a-f0-9]{64}$/;
  private static readonly maxReservations = 8;
  private static readonly maxReservedBytes = 10 * 1024 * 1024;

  private static async active(storage: AttachmentTransaction): Promise<Reservation[]> {
    const reservations = await storage.get<Reservation[]>(this.storageKey) ?? [];

    return reservations.filter((item) => item.expiresAt > Date.now());
  }

  static async reserve(storage: AttachmentTransaction, args: Record<string, unknown>, result: Record<string, unknown>) {
    const data = result.structuredContent;

    if (!Protocol.object(data) || typeof data.uploadTicket !== 'string' ||
        data.uploadTicket.length > 4096 || typeof data.attachmentId !== 'string' ||
        !/^att_[A-Za-z0-9_-]{24}\.[a-f0-9]{64}$/.test(data.attachmentId) ||
        typeof data.mimeType !== 'string' || data.mimeType !== args.mimeType ||
        typeof data.sizeBytes !== 'number' || !Number.isInteger(data.sizeBytes) ||
        data.sizeBytes !== args.sizeBytes || data.sizeBytes < 1 || data.sizeBytes > Protocol.maxAttachmentBytes ||
        typeof data.expiresAt !== 'string' || typeof data.claimExpiresAt !== 'string') {
      throw new Error('Invalid native attachment reservation.');
    }

    const expiresAt = Date.parse(data.expiresAt);
    if (!Number.isFinite(expiresAt) || expiresAt <= Date.now() ||
        expiresAt > Date.now() + 660_000 || !Number.isFinite(Date.parse(data.claimExpiresAt))) {
      throw new Error('Invalid attachment reservation expiry.');
    }

    const reservations = await this.active(storage);
    if (reservations.length >= this.maxReservations ||
        reservations.reduce((total, item) => total + item.sizeBytes, 0) + data.sizeBytes > this.maxReservedBytes) {
      throw new Error('Too many outstanding attachment uploads. Use or let existing reservations expire.');
    }

    const uploadToken = crypto.randomUUID().replaceAll('-', '') + crypto.randomUUID().replaceAll('-', '');
    reservations.push({ digest: await Protocol.digest(uploadToken), uploadTicket: data.uploadTicket,
      attachmentId: data.attachmentId, assistantIdentity: args.assistantIdentity,
      mimeType: data.mimeType, sizeBytes: data.sizeBytes, expiresAt });
    await storage.put(this.storageKey, reservations);

    return { attachmentId: data.attachmentId, uploadToken, mimeType: data.mimeType, sizeBytes: data.sizeBytes,
      name: data.name, expiresAt: data.expiresAt, claimExpiresAt: data.claimExpiresAt };
  }

  static async take(storage: AttachmentTransaction, token: string): Promise<Reservation | undefined> {
    const digest = await Protocol.digest(token);
    const reservations = await this.active(storage);
    const reservation = reservations.find((item) => item.digest === digest);

    if (reservation) {
      await storage.put(this.storageKey, reservations.filter((item) => item.digest !== digest));
    }

    return reservation;
  }

  static async read(request: Request, reservation: Reservation): Promise<string> {
    const mimeType = request.headers.get('content-type')?.split(';', 1)[0].trim();
    if (mimeType !== reservation.mimeType || !request.body) {
      throw new Error('The raw upload must match the prepared MIME type and byte size.');
    }

    const length = request.headers.get('content-length');
    if (length !== null && Number(length) !== reservation.sizeBytes) {
      throw new Error('The raw upload must match the prepared byte size.');
    }

    const reader = request.body.getReader();
    const bytes = new Uint8Array(reservation.sizeBytes);
    let offset = 0;
    let timedOut = false;

    const timer = setTimeout(() => {
      timedOut = true;
      void reader.cancel().catch(() => undefined);
    }, Math.max(1, Math.min(60_000, reservation.expiresAt - Date.now())));

    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }

        if (offset + value.length > bytes.length) {
          throw new Error('Attachment exceeds the prepared byte size.');
        }

        bytes.set(value, offset);
        offset += value.length;
      }
    } catch (error) {
      await reader.cancel();
      throw error;
    } finally {
      clearTimeout(timer);
      reader.releaseLock();
    }

    if (timedOut || offset !== bytes.length) {
      throw new Error('Attachment does not match the prepared byte size.');
    }

    // Conversion happens in the transport, not in the language model.
    const pieces: string[] = [];
    for (let index = 0; index < bytes.length; index += 32768) {
      pieces.push(String.fromCharCode(...bytes.subarray(index, index + 32768)));
    }

    return btoa(pieces.join(''));
  }
}
