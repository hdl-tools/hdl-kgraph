// Each module has a crossing ca -> cb through an expression on a port (#520).
module inverted (input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  sync u (.cb(cb), .d(~a_q), .q(q));
endmodule

module gated (input logic ca, cb, d, en, output logic q);
  logic a_q, e_q;
  always_ff @(posedge ca) begin
    a_q <= d;
    e_q <= en;
  end
  sync u (cb, en ? a_q & e_q : 1'b0, q);
endmodule

module picked (input logic ca, cb, d, input logic [1:0] i, output logic [1:0] q);
  logic [3:0] v;
  always_ff @(posedge ca) v <= {v[2:0], d};
  sync2 u (.cb(cb), .d({v[i], v[0]}), .q(q));
endmodule

module split (input logic ca, cb, d, output logic q);
  logic x, y;
  src u (.ca(ca), .d(d), .q({x, y}));
  always_ff @(posedge cb) q <= x;
endmodule

module reset (input logic ca, cb, d, rst_n, output logic q, q2);
  logic r_q;
  always_ff @(posedge ca) r_q <= rst_n;
  rcap u0 (.cb(cb), .rn(r_q & rst_n), .d(d), .q(q));
  rcap u1 (.cb(ca), .rn(!r_q), .d(d), .q(q2));
endmodule
