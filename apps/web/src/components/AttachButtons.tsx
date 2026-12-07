import { useRef } from "react";
import { Button } from "@/components/ui/button";

// Two pickers because phones choose the picker from `accept`: an images-only input opens Android's
// photo picker, which includes Google Photos; adding PDFs makes it open the plain file browser
// instead, where Google Photos isn't offered.
export function AttachButtons({
  disabled,
  onFiles,
  testIdPrefix,
}: {
  disabled: boolean;
  onFiles: (files: File[]) => void;
  testIdPrefix: string;
}) {
  const photoInputRef = useRef<HTMLInputElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  function picked(event: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (files.length > 0) onFiles(files);
  }

  return (
    <>
      <Button
        type="button"
        variant="secondary"
        disabled={disabled}
        onClick={() => photoInputRef.current?.click()}
        data-testid={`${testIdPrefix}-photo-button`}
      >
        Photo
      </Button>
      <input
        ref={photoInputRef}
        type="file"
        accept="image/*"
        multiple
        className="hidden"
        onChange={picked}
        data-testid={`${testIdPrefix}-photo-input`}
      />
      <Button
        type="button"
        variant="secondary"
        disabled={disabled}
        onClick={() => fileInputRef.current?.click()}
        data-testid={`${testIdPrefix}-image-button`}
      >
        Attach
      </Button>
      <input
        ref={fileInputRef}
        type="file"
        accept="image/*,application/pdf"
        multiple
        className="hidden"
        onChange={picked}
        data-testid={`${testIdPrefix}-image-input`}
      />
    </>
  );
}
