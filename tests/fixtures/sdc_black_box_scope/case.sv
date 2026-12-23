// g.u_bb's Y selects the mux that puts a (ca) on q (cb).
module top(input logic ca, cb, d, e, output logic q);
  logic a, y;
  always_ff @(posedge ca) a <= d;
  if (1) begin : g
    bbcell u_bb (.A(e), .Y(y));
  end
  always_ff @(posedge cb) q <= y ? a : e;
endmodule
