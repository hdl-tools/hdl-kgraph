// #413, #416: a clock from a black-box divider, one in top, one in block g.
module top(input logic ca, cg1, cg2, d1, d2, output logic q1, q2);
  logic k1, k2, a_q, b_q;
  bbdiv u_bb (.I(ca), .O(k1));
  always_ff @(posedge k1) a_q <= d1;
  always_ff @(posedge cg1) q1 <= a_q;
  if (1) begin : g
    bbdiv u_bb (.I(ca), .O(k2));
  end
  always_ff @(posedge k2) b_q <= d2;
  always_ff @(posedge cg2) q2 <= b_q;
endmodule
