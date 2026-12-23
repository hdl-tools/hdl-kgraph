// g declares its own a, next to top's: g.u_bb is on g's, u_bb on top's.
module top(input logic ca, cb, d, e, output logic q, r, y, z);
  logic a;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) q <= a;
  bbcell u_bb (.A(a), .Y(z));
  if (1) begin : g
    logic a;
    always_ff @(posedge ca) a <= e;
    always_ff @(posedge cb) r <= a;
    bbcell u_bb (.A(a), .Y(y));
  end
endmodule
