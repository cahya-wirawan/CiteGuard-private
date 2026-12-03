/* The thesis viewer (TDD §9.3, left pane): the chapter in a read-only CodeMirror
   editor, each audited sentence underlined in its worst claim's colour, each cite
   key underlined in its own claim's colour, and a margin pill per sentence.
   Clicking a sentence or its pill selects its worst claim, clicking a cite key
   that claim. CodeMirror hides its gutters from assistive technology, so the
   pills are mouse targets only; the workbench's claim menu and the j / k keys
   are the keyboard path to the same claims. The text itself is one Tab stop
   (read-only, so the arrow and page keys scroll it), and Tab leaves it: no key
   binding is installed, so the editor never traps the keyboard. */

import { HighlightStyle, StreamLanguage, syntaxHighlighting } from "@codemirror/language";
import { stex } from "@codemirror/legacy-modes/mode/stex";
import {
  EditorState,
  type Extension,
  Facet,
  RangeSet,
  type Range as CmRange,
  StateEffect,
  StateField,
} from "@codemirror/state";
import {
  Decoration,
  type DecorationSet,
  EditorView,
  GutterMarker,
  gutter,
  lineNumbers,
} from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { useEffect, useId, useRef } from "react";

import { type ClaimGroup, type LocatedGroup, VARIANT_LABEL, variantOf } from "@/audit/claims";

/** A claim of a live run that has no verdict yet (W3-03): only its lines are known. */
export interface PendingClaim {
  claim_id: string;
  cite_key: string;
  line_start: number;
  line_end: number;
}

interface ViewerState {
  located: LocatedGroup[];
  pending: PendingClaim[];
  selected: string | null;
  decorations: DecorationSet;
  pills: RangeSet<GutterMarker>;
}

const setLocated = StateEffect.define<LocatedGroup[]>();
const setPending = StateEffect.define<PendingClaim[]>();
const setSelected = StateEffect.define<string | null>();

/** Called with a claim_id when the reader picks a claim in the viewer. */
const onPick = Facet.define<(claimId: string) => void, (claimId: string) => void>({
  combine: (handlers) => handlers[0] ?? (() => {}),
});

function groupLabel(group: ClaimGroup): string {
  const claims = group.claims
    .map((claim) => `${claim.cite_key}: ${VARIANT_LABEL[variantOf(claim)]}`)
    .join(", ");
  const lines =
    group.lineStart === group.lineEnd
      ? `Line ${group.lineStart}`
      : `Lines ${group.lineStart}–${group.lineEnd}`;
  return `${lines}. ${claims}`;
}

const PILL_TEXT = {
  supported: "✓",
  partial: "◐",
  contradicted: "✕",
  "not-found": "?",
  ungrounded: "!",
  remembered: "⚑",
} as const;

class PillMarker extends GutterMarker {
  constructor(
    readonly group: ClaimGroup,
    readonly selected: boolean,
  ) {
    super();
  }

  override eq(other: PillMarker): boolean {
    return other.group === this.group && other.selected === this.selected;
  }

  override toDOM(view: EditorView): Node {
    const variant = variantOf(this.group.primary);
    const button = document.createElement("button");
    button.type = "button";
    button.tabIndex = -1;
    button.className = `cg-pill cg-${variant}${this.selected ? " cg-pill-selected" : ""}`;
    button.dataset.claimId = this.group.primary.claim_id;
    button.setAttribute("aria-pressed", String(this.selected));
    button.title = groupLabel(this.group);
    const count = this.group.claims.length;
    button.textContent = PILL_TEXT[variant] + (count > 1 ? String(count) : "");
    if (this.group.claims.some((claim) => claim.cache_hit)) button.textContent += "⚡";
    button.addEventListener("click", () =>
      view.state.facet(onPick)(this.group.primary.claim_id),
    );
    return button;
  }
}

/** The margin pill of lines whose claims are still being audited. */
class PendingMarker extends GutterMarker {
  constructor(readonly claims: PendingClaim[]) {
    super();
  }

  override eq(other: PendingMarker): boolean {
    return (
      other.claims.length === this.claims.length &&
      other.claims.every((claim, i) => claim.claim_id === this.claims[i]?.claim_id)
    );
  }

  override toDOM(): Node {
    const pill = document.createElement("span");
    pill.className = "cg-pill cg-pending";
    const first = this.claims[0]!;
    const lines =
      first.line_start === first.line_end
        ? `Line ${first.line_start}`
        : `Lines ${first.line_start}–${first.line_end}`;
    pill.title = `${lines}. ${this.claims.map((c) => c.cite_key).join(", ")}: being audited`;
    pill.textContent = "…";
    return pill;
  }
}

function build(
  doc: EditorState["doc"],
  located: LocatedGroup[],
  pending: PendingClaim[],
  selected: string | null,
) {
  const marks: CmRange<Decoration>[] = [];
  const pills: CmRange<GutterMarker>[] = [];
  // Claims still being audited: their lines are tinted and get a pending pill,
  // unless a finished claim of the same sentence already has a pill there.
  const byLine = new Map<number, PendingClaim[]>();
  for (const claim of pending) {
    if (claim.line_start > doc.lines) continue;
    byLine.set(claim.line_start, [...(byLine.get(claim.line_start) ?? []), claim]);
  }
  const occupied = new Set(located.map(({ sentence }) => doc.lineAt(sentence.from).number));
  for (const [line, claims] of [...byLine.entries()].sort(([a], [b]) => a - b)) {
    const last = Math.min(Math.max(...claims.map((c) => c.line_end)), doc.lines);
    for (let number = line; number <= last; number++) {
      marks.push(Decoration.line({ class: "cg-pending-line" }).range(doc.line(number).from));
    }
    if (!occupied.has(line)) pills.push(new PendingMarker(claims).range(doc.line(line).from));
  }
  for (const { group, sentence, cites } of located) {
    const isSelected = group.claims.some((claim) => claim.claim_id === selected);
    const variant = variantOf(group.primary);
    if (sentence.to > sentence.from) {
      marks.push(
        Decoration.mark({
          class: `cg-claim cg-${variant}${isSelected ? " cg-claim-selected" : ""}`,
          attributes: { "data-claim-id": group.primary.claim_id },
        }).range(sentence.from, sentence.to),
      );
    }
    for (const claim of group.claims) {
      const cite = cites.get(claim.claim_id);
      if (!cite) continue;
      marks.push(
        Decoration.mark({
          class: `cg-cite cg-${variantOf(claim)}${claim.claim_id === selected ? " cg-cite-selected" : ""}`,
          attributes: { "data-cite-claim-id": claim.claim_id },
        }).range(cite.from, cite.to),
      );
    }
    pills.push(new PillMarker(group, isSelected).range(sentence.from));
  }
  return {
    decorations: Decoration.set(marks, true),
    pills: RangeSet.of(pills, true),
  };
}

const viewerField = StateField.define<ViewerState>({
  create: () => ({
    located: [],
    pending: [],
    selected: null,
    decorations: Decoration.none,
    pills: RangeSet.empty,
  }),
  update(value, transaction) {
    let { located, pending, selected } = value;
    let changed = false;
    for (const effect of transaction.effects) {
      if (effect.is(setLocated)) [located, changed] = [effect.value, true];
      if (effect.is(setPending)) [pending, changed] = [effect.value, true];
      if (effect.is(setSelected)) [selected, changed] = [effect.value, true];
    }
    return changed
      ? { located, pending, selected, ...build(transaction.state.doc, located, pending, selected) }
      : value;
  },
  provide: (field) => EditorView.decorations.from(field, (value) => value.decorations),
});

/* The editor's colours are the design tokens (TDD §9.2), so it follows the light
   and dark themes without a second theme. */
const theme = EditorView.theme({
  "&": { height: "100%", backgroundColor: "transparent", color: "var(--foreground)" },
  ".cm-scroller": {
    fontFamily: "var(--font-mono)",
    fontSize: "13px",
    lineHeight: "1.75",
  },
  ".cm-content": { padding: "12px 0" },
  ".cm-line": { padding: "0 16px 0 8px" },
  ".cm-gutters": {
    backgroundColor: "transparent",
    color: "var(--muted-foreground)",
    border: "none",
  },
  ".cm-lineNumbers .cm-gutterElement": { padding: "0 4px 0 12px", fontSize: "11px" },
  "&.cm-focused": { outline: "none" },
  // Reached with the keyboard, the chapter shows the focus ring around the
  // visible text (not after a click, which selects a claim).
  "&.cm-focused:has(.cm-content:focus-visible)": {
    outline: "2px solid var(--ring)",
    outlineOffset: "-2px",
  },
  ".cm-content:focus-visible": { outline: "none" },
});

const highlight = HighlightStyle.define([
  { tag: tags.tagName, color: "var(--primary)" },
  { tag: [tags.keyword, tags.atom], color: "var(--status-cached)" },
  { tag: tags.comment, color: "var(--muted-foreground)", fontStyle: "italic" },
  { tag: tags.bracket, color: "var(--muted-foreground)" },
  { tag: tags.number, color: "var(--status-partial)" },
]);

const pickHandlers = EditorView.domEventHandlers({
  click(event, view) {
    const target = event.target instanceof Element ? event.target : null;
    const cite = target?.closest<HTMLElement>("[data-cite-claim-id]");
    const sentence = target?.closest<HTMLElement>("[data-claim-id]");
    const claimId = cite?.dataset.citeClaimId ?? sentence?.dataset.claimId;
    if (!claimId) return false;
    view.state.facet(onPick)(claimId);
    return true;
  },
});

export interface ThesisViewerProps {
  source: string;
  located: LocatedGroup[];
  /** Claims of a live run without a verdict yet. */
  pending?: PendingClaim[];
  selectedClaimId: string | null;
  onSelect: (claimId: string) => void;
}

const NONE: PendingClaim[] = [];

export function ThesisViewer({
  source,
  located,
  pending = NONE,
  selectedClaimId,
  onSelect,
}: ThesisViewerProps) {
  const parent = useRef<HTMLDivElement>(null);
  const help = useId();
  const view = useRef<EditorView | null>(null);
  const select = useRef(onSelect);
  select.current = onSelect;

  useEffect(() => {
    if (!parent.current) return;
    const extensions: Extension[] = [
      EditorState.readOnly.of(true),
      EditorView.editable.of(false),
      EditorView.lineWrapping,
      StreamLanguage.define(stex),
      syntaxHighlighting(highlight),
      viewerField,
      onPick.of((claimId) => select.current(claimId)),
      pickHandlers,
      gutter({
        class: "cg-pill-gutter",
        markers: (v) => v.state.field(viewerField).pills,
      }),
      lineNumbers(),
      theme,
      // A read-only editor is not focusable by default; the reader still needs
      // to reach the text with the keyboard to scroll and read it.
      EditorView.contentAttributes.of({
        tabindex: "0",
        "aria-label": "Thesis chapter",
        "aria-readonly": "true",
        "aria-describedby": help,
      }),
    ];
    const editor = new EditorView({
      parent: parent.current,
      state: EditorState.create({ doc: source, extensions }),
    });
    view.current = editor;
    return () => {
      editor.destroy();
      view.current = null;
    };
  }, [source, help]);

  useEffect(() => {
    view.current?.dispatch({ effects: [setLocated.of(located), setPending.of(pending)] });
  }, [located, pending, source]);

  useEffect(() => {
    const editor = view.current;
    if (!editor) return;
    const effects: StateEffect<unknown>[] = [setSelected.of(selectedClaimId)];
    const entry = located.find(({ group }) =>
      group.claims.some((claim) => claim.claim_id === selectedClaimId),
    );
    if (entry) effects.push(EditorView.scrollIntoView(entry.sentence.from, { y: "center" }));
    editor.dispatch({ effects });
  }, [selectedClaimId, located, source]);

  return (
    <>
      <p id={help} hidden>
        Read-only. Press j or k for the next or previous claim, Escape to clear the selection;
        the Go to claim menu lists every claim.
      </p>
      <div ref={parent} className="cg-viewer h-full" data-testid="thesis-viewer" />
    </>
  );
}
