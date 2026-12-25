library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d : in std_logic; o : out std_logic_vector(4 downto 0)); end;
architecture rtl of top is
  signal a : std_logic_vector(4 downto 0);
  component ea is port (d, ck : in std_logic; q : out std_logic); end component;
  component es is port (q : out std_logic; ck, d : in std_logic); end component;
  component c is port (x, y : in std_logic; z : out std_logic); end component;
  for all : c use entity work.ea port map (ck => y, d => x, q => z);
begin
  g : for i in 0 to 4 generate
    process (ca) begin if rising_edge(ca) then a(i) <= d; end if; end process;
  end generate;
  u : ea port map (a(0), cb, o(0));             -- by position
  v : ea port map (a(1), q => o(1), ck => cb);  -- partly
  w : c port map (a(2), cb, o(2));              -- through the port map of the binding
  x : es port map (o(3), cb, a(3));             -- a SystemVerilog module
  y : work.pk.ea port map (o(4), a(4), cb);     -- a component of a package
end;
