// #327: a_q reaches the crossing net m by two paths, through p1 and
// through p2: a -through on one of them covers only some of them.
module rtop(input logic clk_a, clk_b, d, e, output logic q);
  logic a_q, p1, p2, m;
  always_ff @(posedge clk_a) a_q <= d;
  assign p1 = ~a_q;
  assign p2 = a_q & e;
  assign m = p1 | p2;
  always_ff @(posedge clk_b) q <= m;
endmodule
