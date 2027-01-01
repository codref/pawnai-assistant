import { describe, expect, it } from "vitest";
import { renderMarkdown } from "./markdown";

describe("renderMarkdown", () => {
  it("escapes HTML from the model", () => {
    const html = renderMarkdown('<img src=x onerror="alert(1)"> **ok**');
    expect(html).not.toContain("<img");
    expect(html).toContain("&lt;img");
    expect(html).toContain("<strong>ok</strong>");
  });

  it("renders lists, headings and inline code", () => {
    const html = renderMarkdown("## Sessioni\n- **Demo** con Sean\n- `standup`\n\n1. primo\n2. secondo");
    expect(html).toBe(
      "<h4>Sessioni</h4><ul><li><strong>Demo</strong> con Sean</li><li><code>standup</code></li></ul>" +
        "<ol><li>primo</li><li>secondo</li></ol>",
    );
  });

  it("renders pipe tables and joins paragraph lines", () => {
    const html = renderMarkdown("Riga uno\nriga due\n\n| a | b |\n|---|---|\n| 1 | 2 |");
    expect(html).toBe(
      "<p>Riga uno riga due</p><table><thead><tr><th>a</th><th>b</th></tr></thead>" +
        "<tbody><tr><td>1</td><td>2</td></tr></tbody></table>",
    );
  });

  it("only links http(s) URLs and unwraps wiki links", () => {
    expect(renderMarkdown("[x](javascript:alert(1)) [[note|Nota]]")).toBe("<p>[x](javascript:alert(1)) Nota</p>");
    expect(renderMarkdown("[doc](https://e.x/a)")).toContain('href="https://e.x/a"');
  });

  it("sends onion links to the portal's Tor browser", () => {
    const html = renderMarkdown("[site](http://abc.onion/a?x=1&y=2) [web](https://e.x/b.onion)");
    expect(html).toContain('/tor?url=http%3A%2F%2Fabc.onion%2Fa%3Fx%3D1%26y%3D2"');
    expect(html).toContain('href="https://e.x/b.onion"');
  });
});
