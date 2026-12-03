import { z } from "zod";

// --- Login: passwordless, a one-time code is emailed (Supabase Auth over the project's SMTP) ---
export const EmailSchema = z.string().trim().toLowerCase().email("Email tidak valid");
export const OtpCodeSchema = z.string().trim().regex(/^\d{6,10}$/, "Masukkan kode angka dari email");

// --- Printer setup form (columns of `printers`; the API key goes through the set_printer_credentials RPC) ---
export const PRINTER_API_TYPES = ["octoprint", "moonraker", "bambu"] as const;

const optionalUrl = z
  .string()
  .trim()
  .url("URL tidak valid (contoh: https://printer.example.com)")
  .max(300)
  .optional();

export const PrinterInputSchema = z.object({
  name: z.string().trim().min(1, "Nama wajib diisi").max(80),
  model: z.string().trim().max(80).optional(),
  api_type: z.enum(PRINTER_API_TYPES),
  serial_number: z.string().trim().max(32).optional(),
  base_url: z.string().trim().url("URL tidak valid (contoh: https://printer.example.com)").max(300),
  webcam_url: optionalUrl,
  nozzle_diameter_mm: z.number().positive("Harus > 0").max(2).default(0.4),
  power_watts: z.number().nonnegative("Tidak boleh negatif").max(5000).default(120),
}).superRefine((printer, ctx) => {
  if (printer.api_type === "bambu" && !printer.serial_number) {
    ctx.addIssue({ code: "custom", path: ["serial_number"], message: "Serial number wajib untuk koneksi Bambu LAN" });
  }
});
export type PrinterInput = z.infer<typeof PrinterInputSchema>;

export const ApiKeySchema = z.string().trim().min(1, "API key wajib diisi").max(500);

// --- New print job (insert into `print_jobs`; estimates are copied from the G-code file by a DB trigger) ---
export const NewPrintJobSchema = z.object({
  name: z.string().trim().min(1, "Nama job wajib diisi").max(120),
  project: z.string().trim().max(80).optional(),
  spool_id: z.string().uuid("Pilih spool"),
  printer_id: z.string().uuid().optional(),
  gcode_file_id: z.string().uuid().optional(),
});
export type NewPrintJob = z.infer<typeof NewPrintJobSchema>;
