import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { LibraryBook, LibraryStatus } from "../types";

const KIND_LABEL: Record<string, string> = { adventure: "Adventure", setting: "Setting", guidebook: "Guidebook" };

function levels(b: LibraryBook): string | null {
  if (b.level_min == null) return null;
  return b.level_max != null && b.level_max !== b.level_min ? `levels ${b.level_min}-${b.level_max}` : `level ${b.level_min}`;
}

/** ", K of C chapters stated" for an adventure whose chapters were given estimated levels. */
function statedNote(b: LibraryBook): string {
  if (!b.chapters_estimated && !b.chapters_stated) return "";
  return b.chapters === 1 ? `, ${b.chapters_stated ?? 0} of 1 chapter stated` : `, ${b.chapters_stated ?? 0} of ${b.chapters} chapters stated`;
}

/** The "D&D library" section of Settings: the folder, indexing progress and each book's result. */
export function LibrarySection() {
  const [lib, setLib] = useState<LibraryStatus | null>(null);
  const [path, setPath] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [onlyProblems, setOnlyProblems] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const editing = useRef(false);

  const refresh = async () => {
    try {
      const s = await api.library();
      setLib(s);
      if (!editing.current) setPath(s.path);
    } catch (e) {
      setError(String((e as Error).message));
    }
  };

  useEffect(() => {
    refresh();
  }, []);
  useEffect(() => {
    if (!lib?.progress.running) return;
    const t = setInterval(refresh, 1500);
    return () => clearInterval(t);
  }, [lib?.progress.running]);

  const savePath = async (): Promise<boolean> => {
    setError(null);
    try {
      const s = await api.setLibraryPath(path.trim());
      editing.current = false;
      setLib(s);
      setPath(s.path);
      return true;
    } catch (e) {
      setError(String((e as Error).message));
      return false;
    }
  };

  const start = async (opts: { reindex?: boolean; book?: string } = {}) => {
    if (path.trim() !== (lib?.path ?? "") && !(await savePath())) return;
    setError(null);
    try {
      const r = await api.indexLibrary(opts);
      if (r.already_running && !r.started) setError("Indexing is still stopping — try again in a moment.");
      await refresh();
    } catch (e) {
      setError(String((e as Error).message));
    }
  };

  const running = !!lib?.progress.running;
  const configured = !!lib?.path;
  const folderGone = configured && lib?.path_exists === false;
  const books = lib?.books ?? [];
  const problems = books.filter((b) => b.status === "unreadable");
  const shown = (onlyProblems ? problems : books).slice(0, showAll || onlyProblems ? undefined : 8);
  const hidden = (onlyProblems ? problems : books).length - shown.length;
  const prog = lib?.progress;

  return (
    <section className="manage">
      <div className="lib-head">
        <h4>D&amp;D library</h4>
        {lib && lib.total > 0 && (
          <span className="small lib-ready">
            &#9679; {lib.indexed} of {lib.total} books ready
          </span>
        )}
        {lib && (
          <span className="small muted"> &middot; Outlines: {lib.outlines} {lib.outlines === 1 ? "book" : "books"} checked</span>
        )}
      </div>
      <label>
        Library folder
        <div className="path-row">
          <input
            value={path}
            placeholder="Full path to a folder with campaigns, settings and guidebooks"
            onChange={(e) => {
              editing.current = true;
              setPath(e.target.value);
            }}
            onBlur={() => path.trim() !== (lib?.path ?? "") && !running && savePath()}
            disabled={running}
          />
        </div>
        <small className="muted">
          {folderGone
            ? "That folder no longer exists."
            : configured
            ? "The app looks for these subfolders:"
            : "Point the app at a folder of your own D&D books to start campaigns from published adventures and let the DM look things up. Optional."}
        </small>
      </label>
      {lib?.path_exists && (
        <div className="folders">
          {Object.entries(lib.folders).map(([name, n]) => (
            <span key={name} className={n >= 0 ? "ok" : ""}>
              {n >= 0 ? `✓ ${name}/ · ${n} file${n === 1 ? "" : "s"}` : `${name}/ missing`}
            </span>
          ))}
        </div>
      )}
      <div className="notice-banner small">
        Stays on this computer. Your books are read and indexed here and nothing is uploaded. Guidebook options for books indexed
        before that feature existed are filled in automatically when the app starts (or by Index library).
      </div>
      {lib && !lib.lookup.allowed && <div className="error-banner small">{lib.lookup.reason}</div>}
      <div className="lib-head">
        <span className="small muted">
          {lib && lib.total > 0 && !running ? `${lib.done} of ${lib.total} books done` : ""}
        </span>
        <div className="lib-actions">
          <button className="primary" disabled={running || !path.trim() || folderGone} onClick={() => start()}>
            Index library
          </button>
          {books.length > 0 && (
            <button disabled={running || folderGone} onClick={() => start({ reindex: true })}>
              Re-index all
            </button>
          )}
        </div>
      </div>
      {running && lib && (
        <div className="lib-progress">
          <div className="lib-head">
            <span>
              <b>{prog?.phase === "scanning" ? "Scanning the folder…" : "Indexing..."}</b>{" "}
              {prog?.phase !== "scanning" && (
                <span className="muted small">
                  {lib.done} of {lib.total} books indexed &middot; resumes where it stopped
                </span>
              )}
            </span>
            <button className="link" onClick={() => api.stopLibrary().then(refresh)}>
              Pause
            </button>
          </div>
          <div className="bar">
            <div style={{ width: `${prog?.phase !== "scanning" && lib.total ? (100 * lib.done) / lib.total : 0}%` }} />
          </div>
          {prog?.current && (
            <div className="small muted">
              Now reading: {prog.current} &middot; page {prog.current_page} of {prog.current_pages}
              {lib.ocr_available && " (pages without text are read by OCR, which is slow)"}
            </div>
          )}
        </div>
      )}
      {prog?.error && <div className="error-banner">{prog.error}</div>}
      {error && <div className="error-banner">{error}</div>}
      {books.length > 0 && (
        <>
          <ul className="manage-list">
            {shown.map((b) => (
              <li key={b.path} className={b.status === "unreadable" ? "lib-problem" : undefined}>
                <div className="manage-info">
                  <strong title={b.path}>
                    {b.status === "unreadable" ? (
                      <>
                        {b.path.split("/").pop()} <span className="badge bad">couldn't read</span>
                      </>
                    ) : (
                      <>
                        <span className={`kind ${b.kind}`}>{KIND_LABEL[b.kind] ?? "Other"}</span>
                        {b.title}
                      </>
                    )}
                  </strong>
                  {b.status === "unreadable" ? (
                    <span className="book-reason">{b.reason}</span>
                  ) : b.status === "indexed" ? (
                    <span className="muted small">
                      {b.ocr && b.ocr_pages * 2 >= b.pages && <>indexed (OCR) &middot; </>}
                      {b.path.split("/")[0]}/ &middot; {b.pages} pages
                      {b.ocr_pages > 0 && b.ocr_pages * 2 < b.pages ? ` (${b.ocr_pages} read by OCR)` : ""}
                      {(b.garbled_pages ?? 0) > 0 && <> &middot; {b.garbled_pages} garbled {b.garbled_pages === 1 ? "page" : "pages"}{(b.garbled_left ?? 0) > 0 ? ` (${b.garbled_left} still unreadable: install OCR to read them)` : b.ocr_pages > 0 ? " (read by OCR)" : ""}</>}
                      {b.chapters > 0 && <> &middot; {b.chapters} {b.chapters === 1 ? "chapter" : "chapters"}</>}
                      {b.kind === "adventure" && <> &middot; {b.checked_outline ? "checked outline" : "app's parse"}</>}
                      {(b.options ?? 0) > 0 && <> &middot; {b.options} {b.options === 1 ? "option" : "options"} for the wizard and level-up</>}
                      {levels(b) && <> &middot; {levels(b)}{b.level_src === "monsters" ? " (est. from its monsters)" : ""}{statedNote(b)}</>}
                    </span>
                  ) : (
                    <span className="muted small">
                      {b.status === "indexing" ? `half done (${b.pages_done} of ${b.pages} pages), resumes next run` : "waiting"}
                    </span>
                  )}
                </div>
                {(b.status === "indexed" || b.status === "unreadable") && (
                  <button className="link" disabled={running || folderGone} onClick={() => start({ reindex: true, book: b.path })}>
                    {b.status === "unreadable" ? "Retry" : "Re-index"}
                  </button>
                )}
              </li>
            ))}
          </ul>
          <div className="small muted lib-more">
            {hidden > 0 && (
              <>
                + {hidden} more &middot;{" "}
                <button className="link" onClick={() => setShowAll(true)}>
                  Show all
                </button>{" "}
                &middot;{" "}
              </>
            )}
            {problems.length > 0 && (
              <button className="link" onClick={() => setOnlyProblems(!onlyProblems)}>
                {onlyProblems ? "Show all books" : `Only problems (${problems.length})`}
              </button>
            )}
          </div>
        </>
      )}
    </section>
  );
}
