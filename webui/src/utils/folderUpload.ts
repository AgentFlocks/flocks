/** Folder paths are display metadata; the server continues to own upload storage paths. */
export const MAX_FOLDER_FILES = 200;

export class FolderFileLimitError extends Error {}

export interface DroppedFiles {
  files: File[];
  relativePaths: Map<File, string>;
  hasDirectory: boolean;
}

/** Capture drag entries synchronously, before the browser clears its drag data store. */
export function readDroppedFiles(dataTransfer: DataTransfer): DroppedFiles | Promise<DroppedFiles> {
  const items = Array.from(dataTransfer.items ?? []).filter((item) => item.kind === 'file');
  const entries = items.map((item) => item.webkitGetAsEntry?.() ?? null);
  const fallbackFiles = Array.from(dataTransfer.files);
  const itemFiles = items.map((item) => item.getAsFile());
  const hasDirectory = entries.some((entry) => entry?.isDirectory);
  if (!hasDirectory) {
    return { files: fallbackFiles, relativePaths: new Map(), hasDirectory: false };
  }

  return (async () => {
    const files: File[] = [];
    const relativePaths = new Map<File, string>();
    const addFile = (file: File, path?: string) => {
      if (files.length >= MAX_FOLDER_FILES) throw new FolderFileLimitError();
      files.push(file);
      if (path) relativePaths.set(file, path);
    };
    const visit = async (entry: FileSystemEntry, parent = ''): Promise<void> => {
      const path = parent ? `${parent}/${entry.name}` : entry.name;
      if (entry.isFile) {
        const file = await new Promise<File>((resolve, reject) => {
          (entry as FileSystemFileEntry).file(resolve, reject);
        });
        addFile(file, parent ? path : undefined);
      } else if (entry.isDirectory) {
        const reader = (entry as FileSystemDirectoryEntry).createReader();
        // Chromium returns directory entries in pages (often 100 at a time).
        // Keep reading the same reader until it returns an empty page.
        while (true) {
          const children = await new Promise<FileSystemEntry[]>((resolve, reject) => {
            reader.readEntries(resolve, reject);
          });
          if (children.length === 0) break;
          for (const child of children) await visit(child, path);
        }
      }
    };
    for (let i = 0; i < entries.length; i += 1) {
      if (entries[i]) await visit(entries[i]!);
      else if (itemFiles[i]) addFile(itemFiles[i]!);
    }
    return { files, relativePaths, hasDirectory };
  })();
}
