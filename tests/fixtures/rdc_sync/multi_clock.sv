// #238: a launcher (mc_launch) or a reset flop (mc_flop) clocked by two
// domains (#212) is reported with an `ambiguous` mark, not skipped; a
// launcher and flops on exactly the same clocks (mc_same) never cross.
module mc_launch (input logic clk_a, clk_c, clk_b, req, m1, d, output logic q);
  logic a_q;
  always @(posedge clk_a or posedge clk_c) a_q <= req;
  logic rst_n;
  assign rst_n = a_q & m1;
  always_ff @(posedge clk_b or negedge rst_n) if (!rst_n) q <= 1'b0; else q <= d;
endmodule

module mc_flop (input logic clk_a, clk_b, clk_c, req, m1, d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= req;
  logic rst_n;
  assign rst_n = a_q & m1;
  always @(posedge clk_b or posedge clk_c or negedge rst_n)
    if (!rst_n) q <= 1'b0; else q <= d;
endmodule

module mc_same (input logic clk_b, clk_c, req, m1, d, output logic q);
  logic a_q;
  always @(posedge clk_b or posedge clk_c) a_q <= req;
  logic rst_n;
  assign rst_n = a_q & m1;
  always @(posedge clk_b or posedge clk_c or negedge rst_n)
    if (!rst_n) q <= 1'b0; else q <= d;
endmodule
