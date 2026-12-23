// g_u_bb/A reads both as g.u_bb/A and as the pin of h's g_u.bb.
module top(input logic ca, cb, d, e, output logic q, r, y, z);
  logic a, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) q <= a;
  always_ff @(posedge ca) b <= e;
  always_ff @(posedge cb) r <= b;
  if (1) begin : g
    bbcell u_bb (.A(a), .Y(y));
  end
  if (1) begin : g_u
    bbcell bb (.A(b), .Y(z));
  end
endmodule
