# Reading-copy fonts

Source Serif 4 (body and headings) and Source Sans 3 (labels, contents) for the
document view: the handout PDF and the web page. Slides keep their theme fonts.

Latin subset, woff2, from Fontsource
(`cdn.jsdelivr.net/fontsource/fonts/<family>:vf@latest/latin-wght-<style>.woff2`),
cut to fixed weights (`fonttools varLib.instancer <file> wght=400 --static`): Chromium
embeds a variable font in a PDF as Type 3, which some viewers draw soft.
SIL Open Font License 1.1: `OFL.txt`. Characters outside the subset (arrows,
non-Latin scripts) fall back to the next font in the stack.
