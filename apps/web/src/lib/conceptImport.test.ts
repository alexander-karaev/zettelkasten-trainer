import { describe, expect, test } from "vitest";
import { filesWithExtension, importConceptFiles } from "./conceptImport";

// Note: the old vanilla-JS app had two extra tests here that ran app.js's raw source through
// Node's `vm` module to exercise handleConceptFileSelected against a simulated DOM. That approach
// was specific to the old imperative-DOM architecture and has no equivalent for a React
// component -- the same user-facing behavior (file import wiring into the concept form) is now
// covered by the Playwright e2e suite exercising the real ConceptPanel component in a browser.

function file(name: string, text: string, webkitRelativePath = ""): File {
  const blob = new Blob([text]);
  return Object.assign(blob, {
    name,
    webkitRelativePath,
    lastModified: Date.now(),
    text: async () => text,
  }) as unknown as File;
}

describe("importConceptFiles", () => {
  test("title precedence is explicit title, org title, then full filename; note is preserved", async () => {
    const note = "#+title: ReLU vs sigmoid activation trade-offs\n\nSome math.\n";
    const saved: { title: string; markdown: string }[] = [];
    const save = async (concept: { title: string; markdown: string }) => {
      saved.push(concept);
    };
    await importConceptFiles([file("fallback.org", note)], "My title", save);
    await importConceptFiles([file("fallback.org", note)], "", save);
    await importConceptFiles([file("fallback.md", "No title here")], "", save);
    expect(saved.map((c) => c.title)).toEqual([
      "My title",
      "ReLU vs sigmoid activation trade-offs",
      "fallback.md",
    ]);
    expect(saved[0].markdown).toBe(note);
  });

  test("org title matching handles case, CRLF, whitespace and blank directives", async () => {
    const saved: { title: string }[] = [];
    await importConceptFiles(
      [file("first.org", "  #+TITLE:  A title  \r\nBody"), file("blank.org", "#+title:   \nBody")],
      " ",
      async (c) => {
        saved.push(c);
      },
    );
    expect(saved.map((c) => c.title)).toEqual(["A title", "blank.org"]);
  });

  test("batch import continues after empty files, read errors and failed saves", async () => {
    const saved: { title: string }[] = [];
    const unreadable = Object.assign(new Blob(["x"]), {
      name: "unreadable.org",
      webkitRelativePath: "",
      text: async () => {
        throw new Error("Read failed");
      },
    }) as unknown as File;
    const result = await importConceptFiles(
      [file("empty.org", "  "), unreadable, file("failed.org", "Fail"), file("good.org", "Good"), file("also-good.org", "Also good")],
      "",
      async (concept) => {
        if (concept.title === "failed.org") throw new Error("Save failed");
        saved.push(concept);
      },
    );
    expect(result.saved).toBe(2);
    expect(saved.map((c) => c.title)).toEqual(["good.org", "also-good.org"]);
    expect(result.errors).toHaveLength(3);
    expect(result.errors.join("\n")).toMatch(/empty.org.*empty/);
  });
});

describe("filesWithExtension", () => {
  test("matches case-insensitive extensions and excludes nested folders", () => {
    const files = [
      file("a.org", "", "notes/a.org"),
      file("b.ORG", "", "notes/b.ORG"),
      file("c.md", "", "notes/c.md"),
      file("d.org", "", "notes/sub/d.org"),
      file("org", "", "notes/org"),
    ];
    for (const extension of ["org", ".org", "*.ORG", " org "]) {
      expect(filesWithExtension(files, extension).map((f) => f.name)).toEqual(["a.org", "b.ORG"]);
    }
    expect(filesWithExtension(files, "txt")).toEqual([]);
    for (const extension of ["", ".", "*", "../org"]) {
      expect(() => filesWithExtension(files, extension)).toThrow(/Enter a file extension/);
    }
  });
});
