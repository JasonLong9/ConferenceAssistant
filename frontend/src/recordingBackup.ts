/** Local IndexedDB backup for recording segments so network drops never lose audio. */

export type BackupChunk = {
  id: string;
  sessionId: string;
  meetingId: string;
  sequence: number;
  blob: Blob;
  uploaded: boolean;
  createdAt: number;
};

const DB_NAME = "ca-recording-backup-v1";
const STORE = "chunks";

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE)) {
        const store = db.createObjectStore(STORE, { keyPath: "id" });
        store.createIndex("sessionId", "sessionId", { unique: false });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

export async function saveBackupChunk(chunk: Omit<BackupChunk, "id">): Promise<void> {
  try {
    const db = await openDb();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).put({ ...chunk, id: `${chunk.sessionId}:${chunk.sequence}` });
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    db.close();
  } catch {
    // Best effort: IndexedDB may be disabled in private browsing.
  }
}

export async function markChunkUploaded(sessionId: string, sequence: number): Promise<void> {
  try {
    const db = await openDb();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      const store = tx.objectStore(STORE);
      const req = store.get(`${sessionId}:${sequence}`);
      req.onsuccess = () => {
        if (req.result) store.put({ ...req.result, uploaded: true });
      };
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    db.close();
  } catch {
    // Ignore storage errors.
  }
}

export async function listAllBackupChunks(): Promise<BackupChunk[]> {
  try {
    const db = await openDb();
    const items = await new Promise<BackupChunk[]>((resolve, reject) => {
      const tx = db.transaction(STORE, "readonly");
      const req = tx.objectStore(STORE).getAll();
      req.onsuccess = () => resolve((req.result as BackupChunk[]) || []);
      req.onerror = () => reject(req.error);
    });
    db.close();
    return items.sort((a, b) => a.createdAt - b.createdAt || a.sequence - b.sequence);
  } catch {
    return [];
  }
}

export async function clearSessionBackup(sessionId: string): Promise<void> {
  try {
    const db = await openDb();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      const store = tx.objectStore(STORE);
      const index = store.index("sessionId");
      const req = index.getAllKeys(sessionId);
      req.onsuccess = () => {
        for (const key of req.result || []) store.delete(key);
      };
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
    db.close();
  } catch {
    // Ignore storage errors.
  }
}
