// #238: a synchronous reset launched in clk_a, behind 0 to 3 combinational
// processes, conditioning flops clocked by clk_b. Read as data, a reset
// takes a launch domain through one combinational process at most in the
// CDC report (sr_d0, sr_d1); the deeper ones (sr_d2, sr_d3) are the RDC
// view's `sync_reset_no_synchronizer`. Each is reported in exactly one view.
module sr_d0 (input logic clk_a, clk_b, req, input logic [7:0] d, output logic [7:0] q);
  logic core_rst_n;
  always_ff @(posedge clk_a) core_rst_n <= req;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule

module sr_d1 (input logic clk_a, clk_b, req, m1, input logic [7:0] d, output logic [7:0] q);
  logic soft_q;
  always_ff @(posedge clk_a) soft_q <= req;
  logic core_rst_n;
  assign core_rst_n = soft_q & m1;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule

module sr_d2 (input logic clk_a, clk_b, req, m1, m3, input logic [7:0] d, output logic [7:0] q);
  logic soft_q;
  always_ff @(posedge clk_a) soft_q <= req;
  logic w1;
  assign w1 = soft_q & m1;
  logic core_rst_n;
  assign core_rst_n = w1 & m3;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule

module sr_d3 (input logic clk_a, clk_b, req, m1, m2, m3, input logic [7:0] d,
              output logic [7:0] q);
  logic soft_q;
  always_ff @(posedge clk_a) soft_q <= req;
  logic w1, w2;
  assign w1 = soft_q & m1;
  assign w2 = w1 | m2;
  logic core_rst_n;
  assign core_rst_n = w2 & m3;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule

// Synchronized into clk_b by two flops before the logic: launched in clk_b,
// no crossing.
module sr_synced (input logic clk_a, clk_b, req, m1, m3, input logic [7:0] d,
                  output logic [7:0] q);
  logic soft_q, s1, s2;
  always_ff @(posedge clk_a) soft_q <= req;
  always_ff @(posedge clk_b) begin
    s1 <= soft_q;
    s2 <= s1;
  end
  logic w1;
  assign w1 = s2 & m1;
  logic core_rst_n;
  assign core_rst_n = w1 & m3;
  always_ff @(posedge clk_b) if (!core_rst_n) q <= 0; else q <= d;
endmodule
