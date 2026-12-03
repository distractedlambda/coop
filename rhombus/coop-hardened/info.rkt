#lang info

(define collection 'multi)

(define pkg-desc
  "The hardened coop executable (with LLVM's assertions and trapping UBSan), for the coop library")

(define license 'MIT)

;; The same as coop's version (CMakeLists.txt); scripts/set-version.sh sets it here and in
;; `deps`, and scripts/ci/check-version.sh checks.
(define version "0.1")

;; Like coop-lib's dependencies on the plain executable.
(define deps
  '(("coop-lib" #:version "0.1")
    ("coop-hardened-x86_64-linux" #:version "0.1" #:platform "x86_64-linux")
    ("coop-hardened-aarch64-linux" #:version "0.1" #:platform "aarch64-linux")
    ("coop-hardened-aarch64-macosx" #:version "0.1" #:platform "aarch64-macosx")))
