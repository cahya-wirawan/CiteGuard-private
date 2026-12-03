/**
 * The .bib the author loaded into the corpus view, kept in this browser per project
 * (localStorage), and how a dropped PDF is matched to one of its entries.
 */

import type { BibEntry } from "@/corpus/bibtex";

export interface LoadedBibliography {
  fileName: string;
  loadedAt: string;
  entries: BibEntry[];
}

const storageKey = (projectId: string) => `citeguard.bibliography.${projectId}`;

export function loadBibliography(projectId: string): LoadedBibliography | null {
  try {
    const stored = localStorage.getItem(storageKey(projectId));
    if (!stored) return null;
    const value = JSON.parse(stored) as LoadedBibliography;
    return Array.isArray(value.entries) ? value : null;
  } catch {
    return null;
  }
}

export function saveBibliography(projectId: string, bibliography: LoadedBibliography | null) {
  try {
    if (bibliography) localStorage.setItem(storageKey(projectId), JSON.stringify(bibliography));
    else localStorage.removeItem(storageKey(projectId));
  } catch {
    // Storage full or disabled: the bibliography lasts until the page is left.
  }
}

const compact = (value: string) => value.toLowerCase().replace(/[^a-z0-9]/g, "");

/**
 * The entry a dropped PDF most likely belongs to, among `candidates` (the entries
 * without a PDF yet): its cite key or arXiv ID in the file name, or its DOI's suffix.
 * Only an unambiguous match is returned; otherwise the author picks the key.
 */
export function matchEntry(fileName: string, candidates: BibEntry[]): BibEntry | undefined {
  const stem = fileName.replace(/\.pdf$/i, "");
  const name = compact(stem);
  const unique = (found: BibEntry[]) => (found.length === 1 ? found[0] : undefined);
  const exact = unique(candidates.filter((entry) => compact(entry.key) === name));
  if (exact) return exact;
  const arxiv = /(\d{4}\.\d{4,5})(?:v\d+)?/.exec(stem)?.[1];
  if (arxiv) {
    const byArxiv = unique(candidates.filter((entry) => entry.arxiv === arxiv));
    if (byArxiv) return byArxiv;
  }
  return unique(
    candidates.filter((entry) => {
      const key = compact(entry.key);
      const doiSuffix = entry.doi ? compact(entry.doi.split("/").slice(1).join("/")) : "";
      return (key.length >= 4 && name.includes(key)) || (doiSuffix.length >= 6 && name === doiSuffix);
    }),
  );
}
