// #213: crossings behind several combinational processes. Each module is its
// own top with its own two clocks.

// The issue's reproduction: two assigns between the launching register and a
// 2-flop synchronizer. `assign irq = |(src_q & mask);` is the same hardware.
module cd_two (input logic clk_a, input logic clk_b, input logic rst_n,
               input logic [3:0] d, input logic [3:0] mask, output logic q);
  logic [3:0] src_q, masked;
  logic irq, s0;
  always_ff @(posedge clk_a or negedge rst_n) if (!rst_n) src_q <= '0; else src_q <= d;
  assign masked = src_q & mask;
  assign irq = |masked;
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) begin s0 <= 1'b0; q <= 1'b0; end
    else begin s0 <= irq; q <= s0; end
endmodule

// Three combinational processes deep, the middle one an always_comb.
module cd_three (input logic clk_a, input logic clk_b,
                 input logic [3:0] d, input logic [3:0] mask, output logic q);
  logic [3:0] src_q, masked, flipped;
  logic irq3, s0;
  always_ff @(posedge clk_a) src_q <= d;
  assign masked = src_q & mask;
  always_comb flipped = masked ^ 4'b0101;
  assign irq3 = |flipped;
  always_ff @(posedge clk_b) begin s0 <= irq3; q <= s0; end
endmodule

// A combinational loop on the path: the analysis terminates and still finds it.
module cd_loop (input logic clk_a, input logic clk_b, input logic d, input logic en,
                output logic q);
  logic src_q, la, lb;
  always_ff @(posedge clk_a) src_q <= d;
  assign la = src_q | lb;
  assign lb = la & en;
  always_ff @(posedge clk_b) q <= lb;
endmodule

// A reset launched in clk_a, gated, then gating data: a reset net hands no
// domain on, and reading a reset is not a data crossing.
module cd_reset (input logic clk_a, input logic clk_b, input logic por_n, input logic d,
                 output logic q);
  logic rst_q, rst_n, valid, v1;
  always_ff @(posedge clk_a) rst_q <= por_n;
  assign rst_n = rst_q & por_n;
  assign valid = rst_n & d;
  assign v1 = valid;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= v1;
endmodule
