#lang info

(define collection 'multi)

(define pkg-desc "Client library for coop (Codegen Out Of Process), implementation part")

(define license 'MIT)

;; The same as coop's version (CMakeLists.txt); scripts/set-version.sh sets it here and in
;; `deps`, and scripts/ci/check-version.sh checks.
(define version "0.1")

;; The coop executable comes from the package for the platform, where there is one.
(define deps
  '(("base" #:version "9.3")
    ("rhombus-lib" #:version "1.1")
    ("coop-x86_64-linux" #:version "0.1" #:platform "x86_64-linux")
    ("coop-aarch64-linux" #:version "0.1" #:platform "aarch64-linux")
    ("coop-aarch64-macosx" #:version "0.1" #:platform "aarch64-macosx")))
