// #517: far_q lies two inverters before m, near_q one, a third register (cc)
// is of another clock, and split hands m only near_q: other_q drives n.
module top(input logic ca, cb, cc, d, output logic q, p);
  logic near_q, far_q, other_q, third_q, f1, m, n, k;
  always_ff @(posedge ca) near_q <= d;
  always_ff @(posedge ca) far_q <= d;
  always_ff @(posedge ca) other_q <= d;
  always_ff @(posedge cc) third_q <= d;
  assign f1 = ~far_q;
  assign m = near_q ^ f1 ^ third_q;
  always_ff @(posedge cb) q <= m;
  always_comb begin
    k = near_q;
    n = other_q;
  end
  always_ff @(posedge cb) p <= k;
  wire unused = n;
endmodule
