// #763: `ifdef branches that hold a part of an instance in front of its ports.
module top(input logic ca, cb, d, output logic [5:0] q);
  logic a, r;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge ca) r <= d;

`ifdef FAST
  one u_open (
`else
  two u_open (
`endif
    .c(cb), .d(a), .q(q[0])
  );

`ifndef FAST
  two #(.W(2))
`elsif WIDE
  one #(.W(3))
`else
  one
`endif
  u_name (cb, a, q[1]);

  one
`ifdef WIDE
  u_wide [1:0]
`else
  u_slim
`endif
  (.c(cb), .d(a), .q(q[3:2]));

`ifdef FAST
  one
`else
  two
`endif
  u_ports (.c(cb), .q(q[4]),
`ifdef WIDE
    .d(a)
`else
    .d(d)
`endif
  );

`ifdef FAST
  held
`else
  free
`endif
  u_reset (.c(cb), .rst_n(r), .d(d), .q(q[5]));
endmodule
