#lang info

(define collection 'multi)

(define pkg-desc "Client library for coop (Codegen Out Of Process)")

(define license 'MIT)

(define deps
  '("base"
    "coop-lib"
    "rhombus-lib"))

(define build-deps
  '("rhombus"
    "rhombus-scribble-lib"))

(define implies '("coop-lib"))
