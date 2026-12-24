// #629: crossings from ca to cb through user-defined primitives of cells.v.
module top (input ca, cb, rn, d, e, output [5:0] q);
  wire a_q, mixed, copied, inverted, latched, s0, s1, bad, l_q;
  reg m0, m1, i0, i1, c_q;
  always @(posedge ca) c_q <= d;
  DFFRS u_src (a_q, d, ca, rn, 1'b1);

  // Two flops that are primitives: a synchronizer.
  udp_dff u_s0 (s0, c_q, cb, rn, 1'b1, );
  udp_dff u_s1 (s1, s0, cb, rn, 1'b1, );

  // Logic in front of a flop: none.
  MX2 u_mx (mixed, a_q, e, d);
  DFFRS u_bad (bad, mixed, cb, rn, 1'b1);

  // A buffer and an inverter in front of two flops.
  udp_buf (copied, c_q);
  udp_inv (inverted, c_q);
  always @(posedge cb) begin
    m0 <= copied;
    m1 <= m0;
    i0 <= inverted;
    i1 <= i0;
  end

  udp_latch u_lat (latched, c_q, e);
  assign q = {l_q, latched, i1, m1, bad, s1};
endmodule
