// #823: [rdc] implies = [["rst_a_n", "rst_b_n"]] declares that asserting
// rst_a_n always asserts rst_b_n.
module top (
  input clk,
  input rst_a_n,
  input rst_b_n,
  input rst_c_n,
  input d,
  output reg q,
  output reg p,
  output reg r
);
  reg a, e;
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) a <= 1'b0; else a <= d;
  // a -> q: hidden by the declaration.
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) q <= 1'b0; else q <= a;
  // q -> p: the other way round, still listed.
  always @(posedge clk or negedge rst_a_n) if (!rst_a_n) p <= 1'b0; else p <= q;
  // a -> r: listed, qualified by e once rst_a_n asserts rst_b_n.
  always @(posedge clk or negedge rst_b_n) if (!rst_b_n) e <= 1'b0; else e <= 1'b1;
  always @(posedge clk or negedge rst_c_n) if (!rst_c_n) r <= 1'b0; else if (e) r <= a;
endmodule
