// #236: a scan mux whose select is tied by case analysis. tied_mux.sdc ties
// the scan-mode bit to 0; test_tied_mux.py builds the variants.

// The DFT side, in TCK: the scan-mode bit, scan data and a scan reset.
module tm_dft (input logic tck, input logic d, input logic e,
               output logic scan_mode_o, output logic scan_d_o, output logic scan_rst_no);
  always_ff @(posedge tck) scan_mode_o <= d;
  always_ff @(posedge tck) scan_d_o <= e;
  always_ff @(posedge tck) scan_rst_no <= e;
endmodule

module tm_top (input logic tck, input logic clk, input logic aclk, input logic por_n,
               input logic d, input logic e,
               output logic y_q, output logic z_q, output logic t_q, output logic w_q,
               output logic r_q);
  logic scan_mode, scan_d, scan_rst_n, func_d, y, z, t, w, rst_n;
  logic [1:0] sync_q;
  tm_dft u_dft (.tck(tck), .d(d), .e(e), .scan_mode_o(scan_mode), .scan_d_o(scan_d),
                .scan_rst_no(scan_rst_n));
  // Functional data, in aclk.
  always_ff @(posedge aclk) func_d <= d;

  // The issue's mux: tied to 0, it passes func_d's domain only.
  assign y = scan_mode ? scan_d : func_d;
  always_ff @(posedge clk) y_q <= y;

  // The same mux as an if and as a case in an always_comb.
  always_comb begin
    if (scan_mode == 1'b1) z = scan_d;
    else z = func_d;
  end
  always_ff @(posedge clk) z_q <= z;
  always_comb begin
    case (scan_mode)
      1'b0: t = func_d;
      default: t = scan_d;
    endcase
  end
  always_ff @(posedge clk) t_q <= t;

  // An AND with the tied bit: constant, so scan_d launches nothing through it.
  and u_and (w, scan_d, scan_mode);
  always_ff @(posedge clk) w_q <= w;

  // A DFT reset mux after a reset synchronizer in clk (#225).
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) sync_q <= 2'b00; else sync_q <= {sync_q[0], 1'b1};
  assign rst_n = scan_mode ? scan_rst_n : sync_q[1];
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) r_q <= 1'b0; else r_q <= d;
endmodule
