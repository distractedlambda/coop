#lang info

(define collection 'multi)

(define pkg-desc "Client library for coop (Codegen Out Of Process)")

(define license 'MIT)

;; The same as coop's version (CMakeLists.txt); scripts/set-version.sh sets it here and in
;; `deps`, and scripts/ci/check-version.sh checks.
(define version "0.1")

(define deps
  '(("base" #:version "9.3")
    ("coop-lib" #:version "0.1")
    ("rhombus-lib" #:version "1.1")))

(define build-deps
  '("rhombus"
    "rhombus-scribble-lib"))

(define implies '("coop-lib"))
