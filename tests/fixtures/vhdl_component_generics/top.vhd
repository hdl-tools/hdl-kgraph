library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d : in std_logic; m0, m1, m2, m3 : out std_logic_vector(3 downto 0)); end;
architecture rtl of top is
  signal a : std_logic;
  component ge is
    generic (n : integer := 4);
    port (ck, d : in std_logic; q : out std_logic_vector(3 downto 0));
  end component;
  component gc is
    generic (z : integer := 0; w : integer := 1);
    port (ck, d : in std_logic; q : out std_logic_vector(3 downto 0));
  end component;
  for u1 : gc use entity work.ge generic map (n => w + 1);
  for u2 : gc use entity work.sge generic map (n => w);
begin
  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;
  u0 : ge port map (ck => cb, d => a, q => m0);                         -- the default of the component
  u1 : gc generic map (0, 2) port map (ck => cb, d => a, q => m1);      -- the map of the binding
  u2 : gc generic map (w => 2) port map (ck => cb, d => a, q => m2);    -- a SystemVerilog module
  u3 : work.pk.ge port map (ck => cb, d => a, q => m3);                 -- a value that is not known
end;
