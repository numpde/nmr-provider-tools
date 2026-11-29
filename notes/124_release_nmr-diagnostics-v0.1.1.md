# nmr-diagnostics 0.1.1

Adds a bounded structured projection of public and explicitly authorized input
facts. The projection preserves typed values, their display text, original
occurrences and cause links; inaccessible or oversized evidence has explicit
omission markers. It excludes operator locations and unreviewed foreign prose.
Output owners still establish source access and redact configured credentials.

Composing an already captured failure now applies the surrounding capture's
depth and node bounds. A deep retained cause no longer causes the entire
diagnostic to be replaced by a capture failure. Exception-group children and
owner-supplied relations share one child limit.

The private evidence codec and existing producer API remain compatible. This
package supplies projection, not API persistence or deployment. Installed-wheel
and source-rebuild tests cover source/privacy boundaries, nonfinite scientific
facts, graph reduction and retained-cause composition.
