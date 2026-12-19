// #225 with #222: a functional reset, synchronized into clk, goes through a
// DFT reset mux whose select is a TCK register (the TAP's scan-mode bit).
// rdc_scan.sdc ties the scan mode with set_case_analysis.
module rs_tap (input logic tck, input logic d, output logic scan_mode_o);
  always_ff @(posedge tck) scan_mode_o <= d;
endmodule

module rs_top (input logic clk, input logic tck, input logic por_n, input logic scan_rst_n,
               input logic d, output logic q);
  logic scan_mode, rst_sync_n, rst_n;
  logic [1:0] sync_q;
  rs_tap u_tap (.tck(tck), .d(d), .scan_mode_o(scan_mode));
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) sync_q <= 2'b00; else sync_q <= {sync_q[0], 1'b1};
  assign rst_sync_n = sync_q[1];
  assign rst_n = scan_mode ? scan_rst_n : rst_sync_n;
  always_ff @(posedge clk or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;
endmodule
