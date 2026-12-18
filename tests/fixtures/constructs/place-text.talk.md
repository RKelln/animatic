---
type: Talk
format-version: 1.0
content-version: 1
slug: place-text
title: "Placed text construct"
theme: workshop
status: "construct fixture (spec: The shot directive, flag place=; register check 57) - text at the bottom and top, a continue that inherits it, one that puts it back, and the warned cases."
test-expect: warned
---
<!-- shot: cons-a place=bottom -->
> A quote at the bottom
~ The source

<!-- shot: continue -->
### Still at the bottom

<!-- shot: continue place=center -->
### Back in the middle

<!-- shot: place=top -->
### A title at the top, no media

<!-- shot: cons-b place=middle -->
### A bad value is refused

<!-- shot: cons-b place=bottom -->

Nothing on the slide to place.

<!-- shot: cons-a place=bottom layout=titled -->
### Titled places its own heading
