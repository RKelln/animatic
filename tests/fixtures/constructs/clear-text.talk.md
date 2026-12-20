---
type: Talk
format-version: 1.0
content-version: 1
slug: clear-text
title: "Cleared text construct"
theme: workshop
status: "construct fixture (spec: The shot directive, flag clear; register check 58) - timed and bare clear, a continue that does not inherit it, and the warned cases."
test-expect: warned
---
<!-- shot: cons-a dim=0.5 clear=1 -->
### A title, then the picture

<!-- shot: continue -->
### This one stays

<!-- shot: cons-b clear -->
### Bare clear

<!-- shot: cons-b clear=soon -->
### A bad value is refused

<!-- shot: cons-b clear=2 -->

No text to clear.

<!-- shot: clear=2 -->
### Nothing behind the text

<!-- shot: cons-a clear=2 reveal -->
### Stepped text
- one
- two

<!-- shot: cons-a clear=2 -->
### A countdown
[Timer: 1:00]
