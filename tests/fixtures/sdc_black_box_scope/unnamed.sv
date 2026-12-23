// Two unnamed generate blocks: genblk1.u_bb is on a, genblk2.u_bb on b.
module top(input logic ca, cb, d, e, output logic q, r, y, z);
  logic a, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) q <= a;
  always_ff @(posedge ca) b <= e;
  always_ff @(posedge cb) r <= b;
  if (1) begin
    bbcell u_bb (.A(a), .Y(y));
  end
  if (1) begin
    bbcell u_bb (.A(b), .Y(z));
  end
endmodule
