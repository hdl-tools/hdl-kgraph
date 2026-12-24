// The nets and instances of the blocks have the same names (#476). gg.u and
// lp[*].u are right, hh.u has logic in front, and ii.u does not cross. With X,
// mm.u is on the net of its block, with logic in front of that.
module blocks(input logic ca, cb, d, e, output logic y);
  logic a_q, r;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) r <= d;
  if (1) begin : gg
    logic a_q, o;
    always_ff @(posedge ca) a_q <= d;
    sync2 u(.ck(cb), .d(a_q), .q(o));
  end
  if (1) begin : hh
    logic a_q, o;
    always_ff @(posedge ca) a_q <= d;
    sync2 u(.ck(cb), .d(a_q & e), .q(o));
  end
  if (1) begin : ii
    logic a_q, o;
    always_ff @(posedge cb) a_q <= d;
    sync2 u(.ck(cb), .d(a_q), .q(o));
  end
  for (genvar i = 0; i < 2; i++) begin : lp
    logic a_q, o;
    always_ff @(posedge ca) a_q <= d;
    sync2 u(.ck(cb), .d(a_q), .q(o));
  end
  if (1) begin : mm
`ifdef X
    logic a_q;
    assign a_q = r & e;
`endif
    logic o;
    sync2 u(.ck(cb), .d(a_q), .q(o));
  end
  assign y = r;
endmodule
module sync2(input logic ck, input logic d, output logic q);
  logic m;
  always_ff @(posedge ck) begin
    m <= d;
    q <= m;
  end
endmodule
