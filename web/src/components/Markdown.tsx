// Model output and offer text as markdown: raw HTML is dropped, images are not loaded, only http(s) links.
import ReactMarkdown from "react-markdown";
import { safeHref } from "@/lib/format";

export function Markdown({ text, className = "prose" }: { text: string; className?: string }) {
  return (
    <div className={className}>
      <ReactMarkdown
        skipHtml
        disallowedElements={["img"]}
        unwrapDisallowed
        urlTransform={(url) => safeHref(url) ?? ""}
        components={{
          a: ({ href, children }) =>
            href ? (
              <a href={href} target="_blank" rel="noopener noreferrer nofollow">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
