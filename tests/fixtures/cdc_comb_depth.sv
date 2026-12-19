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

// A reset launched in clk_a, two processes deep, then gating data: a reset
// net takes a domain through one process at most (as before #213), and hands
// none on to the data it gates.
module cd_reset (input logic clk_a, input logic clk_b, input logic por_n, input logic d,
                 output logic q);
  logic rst_q, rst_g, rst_n, valid, v1;
  always_ff @(posedge clk_a) rst_q <= por_n;
  assign rst_g = rst_q | ~por_n;
  assign rst_n = rst_g & por_n;
  assign valid = rst_n & d;
  assign v1 = valid;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= v1;
endmodule

// A clk_a register driving a clk_b flop's asynchronous reset directly is still
// reported (a reset net keeps the domain of a register driving it directly).
module cd_rdc (input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic soft_rst_q;
  always_ff @(posedge clk_a) soft_rst_q <= d;
  always_ff @(posedge clk_b or negedge soft_rst_q) if (!soft_rst_q) q <= 1'b0; else q <= d;
endmodule

// A clock mux two processes from a clk_a register, read as data by a clk_b
// flop (a PLL model reading its own output clock): the clock network takes a
// domain through one process at most, so `mclk` is no crossing. The select
// itself, one process deep and read as data, still is.
module cd_clkmux (input logic clk_a, input logic clk_b, input logic d, input logic en,
                  output logic q, output logic m, output logic s);
  logic sel_q, sel_n, mclk, gclk;
  always_ff @(posedge clk_a) sel_q <= d;
  assign sel_n = ~sel_q;
  assign mclk = sel_n ? clk_a : clk_b;
  assign gclk = mclk & en;
  always_ff @(posedge gclk) q <= d;
  always_ff @(posedge clk_b) m <= mclk;
  always_ff @(posedge clk_b) s <= sel_n;
endmodule
