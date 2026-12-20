// #236 with #238: synchronous resets through a scan mux whose select a case
// analysis ties (tied_mux.sdc's pin path names u_dft/scan_mode_o).
module ts_dft (input logic tck, input logic d, output logic scan_mode_o,
               output logic scan_rst_no);
  always_ff @(posedge tck) scan_mode_o <= d;
  always_ff @(posedge tck) scan_rst_no <= d;
endmodule

module ts_top (input logic tck, input logic clk, input logic aclk, input logic d,
               output logic q1, output logic q2);
  logic scan_mode, scan_rst_n, func_q, rst_a, srst_n, deep_q, y, x, rst_c_n;
  ts_dft u_dft (.tck(tck), .d(d), .scan_mode_o(scan_mode), .scan_rst_no(scan_rst_n));
  always_ff @(posedge aclk) func_q <= d;

  // Two processes deep: the RDC view's synchronous reset. Tied to 0, only
  // func_q (aclk) launches it.
  assign rst_a = scan_mode ? scan_rst_n : func_q;
  assign srst_n = rst_a & d;
  always_ff @(posedge clk) if (!srst_n) q1 <= 1'b0; else q1 <= d;

  // One process deep: the CDC report's. Tied, the scan reset is not picked,
  // and the other operand is a TCK register three processes away: no longer
  // the CDC report's, so the RDC view reports it.
  always_ff @(posedge tck) deep_q <= d;
  assign y = deep_q ^ d;
  assign x = y ^ d;
  assign rst_c_n = scan_mode ? scan_rst_n : x;
  always_ff @(posedge clk) if (!rst_c_n) q2 <= 1'b0; else q2 <= d;
endmodule
