/* The thesis viewer (TDD §9.3, left pane): the chapter in a read-only CodeMirror
   editor, each audited sentence underlined in its worst claim's colour, each cite
   key underlined in its own claim's colour, and a margin pill per sentence.
   Clicking a sentence or its pill selects its worst claim, clicking a cite key
   that claim. CodeMirror hides its gutters from assistive technology, so the
   pills are mouse targets only; the workbench's claim menu and the j / k keys
   are the keyboard path to the same claims. */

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
import { useEffect, useRef } from "react";

import { type ClaimGroup, type LocatedGroup, VARIANT_LABEL, variantOf } from "@/audit/claims";

interface ViewerState {
  located: LocatedGroup[];
  selected: string | null;
  decorations: DecorationSet;
  pills: RangeSet<GutterMarker>;
}

const setLocated = StateEffect.define<LocatedGroup[]>();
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

function build(located: LocatedGroup[], selected: string | null) {
  const marks: CmRange<Decoration>[] = [];
  const pills: CmRange<GutterMarker>[] = [];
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
  create: () => ({ located: [], selected: null, decorations: Decoration.none, pills: RangeSet.empty }),
  update(value, transaction) {
    let { located, selected } = value;
    let changed = false;
    for (const effect of transaction.effects) {
      if (effect.is(setLocated)) [located, changed] = [effect.value, true];
      if (effect.is(setSelected)) [selected, changed] = [effect.value, true];
    }
    return changed ? { located, selected, ...build(located, selected) } : value;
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
  selectedClaimId: string | null;
  onSelect: (claimId: string) => void;
}

export function ThesisViewer({ source, located, selectedClaimId, onSelect }: ThesisViewerProps) {
  const parent = useRef<HTMLDivElement>(null);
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
    ];
    const editor = new EditorView({
      parent: parent.current,
      state: EditorState.create({ doc: source, extensions }),
    });
    editor.contentDOM.setAttribute("aria-label", "Thesis chapter");
    view.current = editor;
    return () => {
      editor.destroy();
      view.current = null;
    };
  }, [source]);

  useEffect(() => {
    view.current?.dispatch({ effects: setLocated.of(located) });
  }, [located, source]);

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

  return <div ref={parent} className="cg-viewer h-full" data-testid="thesis-viewer" />;
}
