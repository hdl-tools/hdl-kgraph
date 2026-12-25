logic u;

module sink (input logic c, x, output logic q);
  always_ff @(posedge c) q <= x;
endmodule

module top (input logic ca, cb, d, output logic [7:0] q);
  import pk::*;
  task from_import;
    q[0] <= v;
  endtask
  task from_unit;
    q[1] <= u;
  endtask
  task set_z;
    base_pk::z <= d;
  endtask
  always_ff @(posedge ca) begin
    v <= d;
    u <= d;
    put_w(d);
    set_z();
  end
  always_ff @(posedge cb) from_import();
  always_ff @(posedge cb) from_unit();
  always_ff @(posedge cb) q[2] <= pk::get_both();
  always_ff @(posedge cb) q[3] <= w;
  always_ff @(posedge cb) q[4] <= own(d);
  wire seen = get_v();
  always_ff @(posedge cb) q[5] <= seen;
  function logic inner(input logic x);
    import pk::v;
    return x & v;
  endfunction
  wire gated;
  and u_g (gated, d, inner(d));
  always_ff @(posedge cb) q[7] <= gated;
  sink u_s (.c(cb), .x(pk::get_v()), .q(q[6]));
endmodule
