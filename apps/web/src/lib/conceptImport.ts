export function filesWithExtension(files: File[] | FileList, extension: string): File[] {
  const suffix = extension.trim().replace(/^\*?\./, "").toLowerCase();
  if (!suffix || /[\\/\s*]/.test(suffix)) {
    throw new Error("Enter a file extension, for example org or .md.");
  }
  return Array.from(files).filter((file) => {
    const path = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
    return path.split("/").length <= 2 && file.name.toLowerCase().endsWith(`.${suffix}`);
  });
}

// Every .org file found anywhere under a chosen folder (including subfolders, unlike
// filesWithExtension's top-level-only concept-conversion pass), read as raw text for the roam
// index -- the server decides which ones are actual roam nodes (have a `:ID:` property).
export async function readOrgFilesRecursively(files: File[] | FileList): Promise<{ path: string; content: string }[]> {
  const orgFiles = Array.from(files).filter((file) => file.name.toLowerCase().endsWith(".org"));
  const entries: { path: string; content: string }[] = [];
  for (const file of orgFiles) {
    const path = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
    entries.push({ path, content: await file.text() });
  }
  return entries;
}

export interface ImportConceptResult {
  saved: number;
  errors: string[];
}

export async function importConceptFiles(
  files: File[],
  enteredTitle: string,
  save: (concept: { title: string; markdown: string }) => Promise<void>,
): Promise<ImportConceptResult> {
  const result: ImportConceptResult = { saved: 0, errors: [] };
  for (const file of files) {
    try {
      const markdown = await file.text();
      if (!markdown.trim()) throw new Error("The file is empty.");
      const noteTitle = markdown.match(/^[\t ]*#\+title:[\t ]*(.*)$/im)?.[1]?.trim();
      const title = enteredTitle.trim() || noteTitle || file.name;
      await save({ title, markdown });
      result.saved += 1;
    } catch (error) {
      result.errors.push(`${file.name}: ${(error as Error).message || String(error)}`);
    }
  }
  return result;
}
