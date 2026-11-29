#include "diagnostics.h"

#include "llvm/IR/DiagnosticHandler.h"
#include "llvm/IR/DiagnosticInfo.h"
#include "llvm/IR/DiagnosticPrinter.h"
#include "llvm/IR/LLVMContext.h"
#include "llvm/Support/raw_ostream.h"

using namespace llvm;

namespace coop {

namespace {

Severity severity(DiagnosticSeverity S) {
  switch (S) {
  case DS_Error:
    return Severity::Error;
  case DS_Warning:
    return Severity::Warning;
  case DS_Remark:
    return Severity::Remark;
  case DS_Note:
    return Severity::Note;
  }
  return Severity::Error;
}

// Inherits DiagnosticHandler's remark filters, which follow LLVM's -pass-remarks options.
class Collector : public DiagnosticHandler {
public:
  explicit Collector(std::vector<Diagnostic> &Diags) : Diags(Diags) {}

  bool handleDiagnostics(const DiagnosticInfo &DI) override {
    std::string Message;
    raw_string_ostream OS(Message);
    DiagnosticPrinterRawOStream DP(OS);
    DI.print(DP);
    Diags.push_back({severity(DI.getSeverity()), std::move(Message)});
    // Handled: LLVM neither prints it nor, for an error, exits.
    return true;
  }

private:
  std::vector<Diagnostic> &Diags;
};

} // namespace

void collectDiagnostics(LLVMContext &Ctx, std::vector<Diagnostic> &Diags) {
  Ctx.setDiagnosticHandler(std::make_unique<Collector>(Diags), /*RespectFilters=*/true);
}

std::optional<std::string> firstError(ArrayRef<Diagnostic> Diags, size_t Since) {
  for (const Diagnostic &D : Diags.drop_front(std::min(Since, Diags.size())))
    if (D.Sev == Severity::Error)
      return D.Message;
  return std::nullopt;
}

} // namespace coop
