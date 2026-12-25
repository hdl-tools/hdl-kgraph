// #588: comments between the tokens of an expression and behind an attribute.
module gray_block (input logic ca, cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] b, q, s;
  always_ff @(posedge ca) b <= d;
  always_ff @(posedge ca) q <= b ^ /* gray */ (b >> 1);
  always_ff @(posedge cb) begin s <= q; r <= s; end
endmodule

module gray_line (input logic ca, cb, input logic [3:0] d, output logic [3:0] r);
  logic [3:0] b, q, s;
  always_ff @(posedge ca) b <= d;
  always_ff @(posedge ca)
    q <= b ^  // gray
         (b >> 1);
  always_ff @(posedge cb) begin s <= q; r <= s; end
endmodule

module attribute_line (input logic ca, cb, d, output logic r, t);
  logic q;
  (* ASYNC_REG = "TRUE" *)  // first stage
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) s <= q;
  always_ff @(posedge cb) r <= s;
  always_ff @(posedge cb) t <= s;
endmodule

module attribute_block (input logic ca, cb, d, output logic r, t);
  logic q;
  (* ASYNC_REG = "TRUE" *) /* first stage */ logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) s <= q;
  always_ff @(posedge cb) r <= s;
  always_ff @(posedge cb) t <= s;
endmodule

module element (input logic ca, cb, input logic [3:0] d, output logic r);
  logic [3:0] q;
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) begin s <= ~ /* low */ q[1 /* ready */]; r <= s; end
endmodule

module shift (input logic ca, cb, d, output logic r);
  logic q;
  logic [2:0] s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) s <= {s[1:0],  // the older ones
                                q};
  assign r = s[2];
endmodule
